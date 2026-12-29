import assert from 'node:assert/strict'
import path from 'node:path'
import { calibrateOperatorDesk, call, navigate, setWorkspaceTheme } from './contract_browser_support.mjs'
import { waitForSpectrumInk } from './legacy_desk_test_support.mjs'

export async function checkAnalysisNotices(page, checks, output) {
  const host = page.locator('.analysis-page')
  const button = name => host.getByRole('button', { name, exact: true })
  const samples = (await call(page, '/api/v1/analyses/options')).samples
  const ids = ['QA01', 'QA02'].map(name => samples.find(s => s.sample_name === name).id)
  await call(page, '/api/v1/methods/current', { method_id: samples[0].method_id })
  await call(page, '/api/v1/settings', { analysis: { log_analysis: false, look_band: false } }, 'PATCH')
  const run = await call(page, '/api/v1/analyses/runs', {
    name: '光谱偏移复核', acquisition_sample_ids: ids, calculation_profile: 'modern_v1',
  })
  const open = async () => {
    await page.reload()
    await page.getByTestId('workspace').waitFor()
    await navigate(page, 'analysis-tests', '样品分析', '.analysis-page')
    await waitForSpectrumInk(host.locator('.analysis-desk-spectrum'))
    assert.equal(await host.getByLabel('选择分析批次').inputValue(), String(run.id))
  }
  await open()
  await button('校参考线').click()
  const preview = host.getByRole('button', { name: /查看光谱提示/ })
  await preview.click()
  const calibration = host.getByRole('dialog', { name: '校参考线', exact: true })
  assert.match(await calibration.getByLabel('光谱提示明细').innerText(), /基线位置漂移.*实测 457/)
  await calibration.getByRole('button', { name: '关闭', exact: true }).click()
  assert.ok(await button('开始测量').isDisabled())
  checks.push('校线失败显示基线偏移，原测量门禁保留')

  await host.locator('.analysis-sample-rail').getByRole('button', { name: /QA02/ }).click()
  await preview.waitFor({ state: 'hidden' })
  await calibrateOperatorDesk(page, host)
  await button('开始测量').click()
  const dialog = host.getByRole('dialog', { name: '分析计算', exact: true })
  await dialog.waitFor()
  const entries = await dialog.getByLabel('光谱提示明细').locator('li').allInnerTexts()
  assert.equal(entries.length, 2)
  assert.ok(entries.some(text => /QA01.*基线位置漂移/.test(text)))
  assert.ok(entries.some(text => /QA02.*CCD1.*定位峰位偏移.*实测 557，偏移 -44 点/.test(text)))
  await dialog.screenshot({ path: path.join(output, 'calculation-notices.png') })
  await dialog.getByRole('button', { name: '取消', exact: true }).click()
  const measured = await call(page, '/api/v1/analyses/runs/' + run.id)
  assert.equal(measured.status, 'completed')
  assert.equal(measured.line_results.length, 6)
  assert.equal(measured.interventions.length, 0)
  checks.push('关闭测量日志仍显示两条提示，整批完成，无需人工接管')

  await page.setViewportSize({ width: 1060, height: 680 })
  await open()
  await setWorkspaceTheme(page, 'dark')
  await button('光谱提示 2').click()
  const history = host.getByRole('dialog', { name: '光谱提示', exact: true })
  assert.deepEqual(await history.locator('li').allInnerTexts(), entries)
  await page.screenshot({ path: path.join(output, 'spectral-notices.png') })
  await history.getByRole('button', { name: '关闭光谱提示' }).click()
  assert.ok(await host.locator('.analysis-hero').evaluate(node => node.scrollWidth <= node.clientWidth + 1))
  await setWorkspaceTheme(page, 'light')
  await page.setViewportSize({ width: 1280, height: 720 })
  checks.push('重开批次可从顶部回看光谱提示，窄窗无横向溢出')
}
