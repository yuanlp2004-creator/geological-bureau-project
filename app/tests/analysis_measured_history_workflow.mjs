import assert from 'node:assert/strict'
import { calibrateOperatorDesk, call, navigate } from './contract_browser_support.mjs'
import { waitForSpectrumInk } from './legacy_desk_test_support.mjs'

export async function checkAnalysisHistory(page, checks, fixture) {
  const host = page.locator('.analysis-page')
  const plot = host.locator('.analysis-desk-spectrum')
  const batch = host.getByLabel('选择分析批次')
  const marker = plot.locator(`[data-marker-key="${fixture.line_id}"]`)
  const position = async () => Number(await marker.getAttribute('data-marker-position'))
  const create = () => call(page, '/api/v1/analyses/runs', { name: '同名历史分析',
    acquisition_sample_ids: [fixture.sample_id], calculation_profile: 'legacy_2_0_2', slow_mode: false })
  const openAnalysis = async () => {
    await page.reload()
    await page.getByTestId('workspace').waitFor()
    await navigate(page, 'analysis-tests', '样品分析', '.analysis-page')
    await waitForSpectrumInk(plot)
  }
  const settings = await call(page, '/api/v1/settings')
  const run = await create()
  const endpoint = '/api/v1/analyses/runs/' + run.id
  await call(page, '/api/v1/settings', { analysis: { ...settings.analysis, look_band: true, wait_time_ms: 1200 } }, 'PATCH')
  try {
    await openAnalysis()
    assert.equal(await batch.inputValue(), String(run.id))
    await calibrateOperatorDesk(page, host)
    await host.getByRole('button', { name: '开始测量', exact: true }).click()
    await page.waitForFunction(id => document.querySelector('[aria-label="选择分析谱线"]')?.value === id, fixture.line_id)
    await host.getByRole('button', { name: '暂停测量', exact: true }).click()
    await page.waitForFunction(() => document.querySelector('[aria-label="继续测量"]:enabled'))
    const initial = await position()
    await page.keyboard.press('Control+ArrowRight')
    assert.equal(await position(), initial + 1)
    await page.keyboard.press('Space')
    const dialog = page.getByRole('dialog', { name: '分析计算', exact: true })
    await dialog.waitFor()
    const measured = await call(page, endpoint)
    assert.equal(measured.measurement_calibration.positions[fixture.line_id].measured_point, initial - 1)
    assert.equal(measured.line_results.find(row => row.line_id === fixture.line_id).peak_position, initial)
    assert.equal(measured.interventions.at(-1).action, 'accept')
    assert.equal(await position(), initial + 1)
    await dialog.getByRole('button', { name: '取消', exact: true }).click()
    const aligned = async () => {
      await waitForSpectrumInk(plot)
      assert.equal(await position(), initial + 1)
      assert.equal(await marker.locator('circle').getAttribute('cx'),
        await plot.locator('svg.spectrum-plot circle.plot-cursor').getAttribute('cx'))
    }
    await aligned()
    await plot.locator('svg.spectrum-plot > .plot-background').click({ button: 'right', position: { x: 10, y: 35 } })
    await page.getByRole('menuitem', { name: '分析操作', exact: true }).click()
    const refreshed = page.waitForResponse(reply => new URL(reply.url()).pathname === endpoint + '/spectra/0')
    await page.getByRole('menuitem', { name: '重新读取谱图', exact: true }).click()
    await refreshed
    await aligned()
    checks.push('慢进确认后绿点和十字线对齐实际测量点，重读保持一致，F9 校线回执仍保留原点')
  } finally {
    await call(page, '/api/v1/settings', { analysis: settings.analysis }, 'PATCH')
  }

  for (let i = 0; i < 50; i++) await create()
  await openAnalysis()
  const older = batch.locator(`option[value="${run.id}"]`)
  const latest = await batch.inputValue()
  assert.equal(await older.count(), 0)
  await batch.selectOption('earlier')
  await older.waitFor({ state: 'attached' })
  assert.equal(await batch.inputValue(), latest)
  assert.ok((await older.textContent()).includes('#' + run.id))
  const loading = page.waitForResponse(reply => new URL(reply.url()).pathname === endpoint)
  await batch.selectOption(String(run.id))
  await loading
  await host.getByRole('button', { name: '显示结果', exact: true }).waitFor()
  await page.locator('[data-navigation-group="workspace"]').click()
  await host.waitFor({ state: 'hidden' })
  await navigate(page, 'analysis-tests', '样品分析', '.analysis-page')
  await waitForSpectrumInk(plot)
  assert.equal(await batch.inputValue(), String(run.id))
  await batch.selectOption('earlier')
  await batch.locator('option[value="earlier"]').waitFor({ state: 'detached' })
  assert.equal(await older.count(), 1)
  checks.push('同名分析按编号区分，翻页找回第 51 条，跨页面恢复该批次且再次翻页无重复')
}
