import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { call, openMethodLines } from './contract_browser_support.mjs'

export async function checkStandardPointsGrid(page, checks) {
  let method = await call(page, '/api/v1/methods', { name: `标准点复核${String(Date.now()).slice(-6)}` })
  const input = JSON.parse(await readFile(new URL('./fixtures/station17-line.json', import.meta.url), 'utf8'))
  input.wavelength_nm = Number(input.wavelength_nm.toFixed(4))
  input.actual_wavelength_nm = Number(input.actual_wavelength_nm.toFixed(4))
  input.standard_points = [
    { name: 'S2', value: 2.0999999046325684, active: true, original_intensity: 10, intensity_valid: true },
    { name: 'S5', value: 20.5, active: false, original_intensity: 20, intensity_valid: true },
    { name: 'S10', value: 500, active: true },
    { name: 'S50', value: 1000, active: true },
  ]
  method = await call(page, `/api/v1/methods/${method.id}/lines`, input)
  const lineId = method.changed_line_id
  const url = `/api/v1/methods/${method.id}/lines`
  // The sparse fixture represents already imported names after the method's storage mode was updated.
  const methodsUrl = /\/api\/v1\/methods$/
  const importMarker = async (route) => {
    if (route.request().method() !== 'GET') return route.continue()
    const response = await route.fetch()
    const methods = await response.json()
    for (const item of methods) {
      if (item.id === method.id) item.version.legacy_imported = true
    }
    await route.fulfill({ response, json: methods })
  }
  await page.route(methodsUrl, importMarker)
  await page.reload()
  await page.getByTestId('workspace').waitFor()
  await openMethodLines(page, method.id)
  await page.getByRole('button', { name: '标准点详情', exact: true }).click()
  await page.locator('.spectral-line-card').filter({ hasText: `${input.element} ${input.wavelength_nm.toFixed(4)} nm` }).click()

  const editor = page.locator('.spectral-editor-surface')
  const section = editor.getByRole('region', { name: '标准点', exact: true })
  const table = section.getByRole('table')
  const cell = (number) => table.getByLabel(`S${number} 含量 / 浓度`, { exact: true })
  const value = (number) => cell(number).locator('..').locator('.standard-point-display')
  const save = page.locator('.spectral-actions').getByRole('button', { name: '确定', exact: true })
  assert.deepEqual(await table.getByRole('columnheader').allTextContents(), ['S', ...Array.from({ length: 10 }, (_, n) => String(n))])
  assert.deepEqual(await table.getByRole('rowheader').allTextContents(), ['', '10', '20', '30', '40'])
  assert.equal(await table.getByRole('textbox').count(), 50)
  assert.equal(await cell(0).inputValue(), '')
  assert.equal(await value(1).textContent(), '2.1')
  assert.equal(await cell(1).inputValue(), '2.0999999046325684')
  assert.equal(await cell(9).inputValue(), '500')
  assert.equal(await cell(49).inputValue(), '1000')
  await cell(4).click()
  assert.equal(await section.getByLabel('名称').inputValue(), 'S5')
  assert.equal(await section.getByRole('checkbox', { name: '启用' }).isChecked(), false)
  assert.equal(await section.getByRole('button', { name: '删除标准点' }).isDisabled(), true)

  let writes = 0
  const listener = (request) => { if (request.url().endsWith(`/lines/${lineId}`) && request.method() === 'PATCH') writes++ }
  page.on('request', listener)
  try {
    await cell(1).fill('10000000')
    await save.click()
    assert.equal(writes, 0)
    assert.equal(await cell(1).getAttribute('aria-invalid'), 'true')
    await cell(1).press('Escape')
    assert.equal(await cell(1).inputValue(), '2.0999999046325684')
    await cell(1).fill('2.2')
    await cell(1).press('Enter')
    assert.equal(await cell(2).evaluate((node) => node === document.activeElement), true)
    await cell(2).fill('3.5')
    await cell(2).press('Enter')
    // Clear the new point, then recreate it in the same slot.
    await cell(2).fill('')
    await cell(2).press('Enter')
    assert.equal(await cell(2).inputValue(), '')
    await cell(2).fill('3.5')
    const pending = page.waitForResponse((response) => response.url().endsWith(`/lines/${lineId}`) && response.request().method() === 'PATCH')
    await save.click()
    assert.equal((await pending).status(), 200)
    assert.equal(writes, 1)
  } finally {
    page.off('request', listener)
  }
  const saved = (await call(page, url)).lines.find((line) => line.id === lineId).standard_points
  assert.deepEqual(saved.map(({ name, value, active }) => [name, value, active]), [
    ['S2', 2.2, true], ['S5', 20.5, false], ['S10', 500, true], ['S50', 1000, true], ['S3', 3.5, true],
  ])
  assert.equal(saved[0].intensity_valid, false)
  assert.equal(saved[1].original_intensity, 20)
  assert.equal(saved[1].intensity_valid, true)

  const notice = page.getByTestId('spectral-lines-panel').getByRole('alert')
    .filter({ hasText: '标准点 S6 和 S9 的数值重复' })
  const close = page.getByRole('button', { name: '关闭谱线提示', exact: true })
  const displayValidationError = async () => {
    const pending = page.waitForResponse(response => response.url().endsWith(`/lines/${lineId}`) &&
      response.request().method() === 'PATCH')
    await save.click()
    const response = await pending
    assert.equal(response.status(), 422)
    const { detail } = await response.json()
    assert.equal(detail.code, 'invalid_spectral_line')
    assert.deepEqual(detail.details.validation_errors.map(({ code, field, related_field }) => [code, field, related_field]),
      [['standard_value_duplicate', 'lines.1.standard_points.5.value', 'lines.1.standard_points.2.value']])
    await notice.waitFor()
    assert.equal(await cell(6).getAttribute('aria-invalid'), 'true')
    assert.equal(await cell(9).getAttribute('aria-invalid'), 'true')
    assert.equal(await cell(1).getAttribute('aria-invalid'), 'false')
  }
  // Repeat an existing standard value to surface a real API validation error.
  await cell(6).fill('500')
  await cell(6).press('Enter')
  await displayValidationError()
  assert.equal(await notice.locator('..').getByRole('button', { name: '定位', exact: true }).count(), 0)
  await cell(6).focus()
  const outline = slot => cell(slot).evaluate(node => getComputedStyle(node).boxShadow)
  assert.equal(await outline(6), await outline(9))
  await close.focus()
  await close.press('Enter')
  await notice.waitFor({ state: 'hidden' })
  assert.equal(await cell(6).inputValue(), '500')

  await displayValidationError()
  const refresh = page.getByRole('button', { name: '刷新页面', exact: true })
  const originalDocument = await page.evaluate(() => performance.timeOrigin)
  await refresh.click()
  const discard = page.getByRole('alertdialog', { name: '放弃未保存的修改', exact: true })
  await discard.getByRole('button', { name: '继续编辑', exact: true }).click()
  assert.equal(await page.evaluate(() => performance.timeOrigin), originalDocument)
  assert.ok(await notice.isVisible())
  assert.equal(await cell(6).inputValue(), '500')

  const health = page.waitForResponse(response => new URL(response.url()).pathname === '/health')
  const reloaded = page.waitForEvent('domcontentloaded')
  await refresh.click()
  await discard.getByRole('button', { name: '放弃修改', exact: true }).click()
  await reloaded
  assert.ok((await health).ok())
  await page.getByTestId('spectral-lines-panel').waitFor()
  assert.notEqual(await page.evaluate(() => performance.timeOrigin), originalDocument)
  assert.equal(await page.evaluate(() => performance.getEntriesByType('navigation')[0].type), 'reload')
  await notice.waitFor({ state: 'hidden' })
  await openMethodLines(page, method.id)
  await page.getByRole('button', { name: '标准点详情', exact: true }).click()
  await page.locator('.spectral-line-card').filter({ hasText: `${input.element} ${input.wavelength_nm.toFixed(4)} nm` }).click()
  assert.equal(await cell(6).inputValue(), '')

  await cell(6).fill('500')
  await cell(6).press('Enter')
  await displayValidationError()
  assert.deepEqual((await call(page, url)).lines.find((line) => line.id === lineId).standard_points, saved)
  await cell(6).fill('')
  await cell(6).press('Enter')
  await notice.waitFor({ state: 'hidden' })
  assert.equal(await cell(9).getAttribute('aria-invalid'), 'false')
  assert.equal(await save.isDisabled(), true, '撤销重复标准值后已恢复原值，不重复写入')
  await cell(6).fill('501')
  await cell(6).press('Enter')
  const corrected = page.waitForResponse(response => response.url().endsWith(`/lines/${lineId}`) &&
    response.request().method() === 'PATCH')
  await save.click()
  assert.equal((await corrected).status(), 200)

  checks.push('标准点表固定 5×10，迁入名称还原为旧编号显示，空格录入、回车换格、清空、取消及数值门禁通过')
  checks.push('通过真实谱线接口保存和读回五个点；保留现有样号、启用状态和未修改点的强度')
  checks.push('重复标准值提示使用显示编号，双格标红，修正后清除并可保存')
  checks.push('键盘关闭提示保留草稿。取消刷新保留页面和草稿，确认刷新重载文档并回到分析谱线，已保存数据仍可读')
  return { method, lineId, table, section, removeImportMarker: () => page.unroute(methodsUrl, importMarker) }
}
