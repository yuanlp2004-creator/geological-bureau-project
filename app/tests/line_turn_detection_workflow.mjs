import assert from 'node:assert/strict'
import path from 'node:path'
import { call, openMethodLines } from './contract_browser_support.mjs'

export async function checkLineTurnDetection(page, result, output) {
  const check = message => result.checks.push(message)
  await page.reload()
  await page.locator('[data-navigation-group="methods"]').waitFor()
  const method = await call(page, '/api/v1/methods/1')
  const published = await call(page, '/api/v1/methods/1/lines?version=3')
  const target = published.lines.find(line => line.id === 'AL')
  const alternate = published.lines.find(line => line.id === 'IS')
  assert.ok(target && alternate)
  assert.equal(target.wavelength_nm, 252.737748321013)
  const requests = []
  const record = request => { if (request.method() === 'POST' && /\/methods\/1\/lines\/detect$/.test(request.url())) requests.push(request.postDataJSON()) }
  page.on('request', record)
  const host = await openMethodLines(page, 1)
  const list = host.locator('.spectral-list-surface')
  const editor = host.locator('.spectral-editor-surface')
  const input = label => editor.locator('label.field').filter({ has: page.getByText(label, { exact: true }) }).locator('input')
  const card = editor.locator('.detectability-card')
  const choose = async line => {
    await list.locator('.spectral-line-card').filter({ has: page.locator('strong', { hasText: `${line.element} ${line.wavelength_nm.toFixed(4)} nm` }) }).click()
  }
  const expected = async angle => {
    await card.filter({ hasText: `(${angle}°)` }).waitFor()
    await page.waitForFunction(() => document.querySelector('.spectral-editor-surface .detectability-card code')?.textContent === 'detectable')
  }
  const actions = host.locator('.spectral-actions')
  const confirm = actions.getByRole('button', { name: '确定', exact: true })
  const cancel = actions.getByRole('button', { name: '取消', exact: true })
  const theory = editor.locator('[data-line-field="wavelength_nm"]')
  const actual = editor.getByLabel('实际波长 (nm)', { exact: true })
  const changeActual = async line => {
    const next = line.wavelength_nm + .001
    const sent = page.waitForRequest(r => r.method() === 'POST' && r.url().endsWith('/methods/1/lines/detect') &&
      r.postDataJSON().line_id === line.id && r.postDataJSON().actual_wavelength_nm === next)
    await actual.fill(String(next))
    await actual.blur()
    await sent
  }
  await choose(target)
  assert.equal(await confirm.isDisabled(), true)
  assert.equal(await theory.getAttribute('title'), `${target.wavelength_nm} nm`)
  assert.equal(await editor.locator('.spectral-identity input, .spectral-identity select').count(), 1)
  await changeActual(target)
  await expected(17)
  assert.equal(await confirm.isEnabled(), true)
  await cancel.click()
  assert.equal(await actual.inputValue(), String(target.actual_wavelength_nm))
  check('已有谱线只可修正实际波长，理论值保留原精度，修改后仍绑定17°')

  await choose(alternate)
  await changeActual(alternate)
  await expected(4)
  await cancel.click()
  const previous = requests.length
  await choose(target)
  await changeActual(target)
  await expected(17)
  assert.ok(requests.slice(previous).some(request => request.line_id === 'AL' && request.wavelength_nm === target.wavelength_nm))
  await cancel.click()
  check('两条谱线分别修正实际波长后，仍按各自标识检测转角')

  const detectPattern = /\/methods\/1\/lines\/detect$/
  let pending
  await page.route(detectPattern, async route => {
    if (route.request().postDataJSON().line_id === 'AL') { pending = route.request(); await new Promise(resolve => setTimeout(resolve, 800)) }
    await route.continue()
  })
  await choose(alternate); await expected(4)
  await choose(target)
  await changeActual(target)
  await cancel.click()
  await choose(alternate)
  await expected(4)
  await page.waitForTimeout(1100)
  assert.ok(pending)
  assert.ok((await card.textContent()).includes('(4°)'))
  await page.unroute(detectPattern)
  check('上一谱线的慢响应不覆盖当前谱线检测结果')

  await choose(target); await expected(17)
  assert.equal(await actual.evaluate(input => input.checkValidity()), true)
  await actual.fill('159')
  await actual.blur()
  assert.equal(await actual.evaluate(input => input.checkValidity()), false)
  await actual.fill(String(target.wavelength_nm + .31))
  await actual.blur()
  await page.waitForFunction(() => document.querySelector('.spectral-editor-surface .detectability-card code')?.textContent === 'sample_line_turn_missing')
  assert.equal(await page.locator('.spectral-actions').getByRole('button', { name: '确定', exact: true }).isDisabled(), true)
  await actual.fill(String(target.actual_wavelength_nm)); await actual.blur(); await expected(17)
  check('完整精度波长可原样保存，范围与偏差非法输入仍被拦截')
  const peak = editor.locator('[data-line-field="lower_peak"]')
  await peak.fill(String(Number(await peak.inputValue()) + 1))
  await peak.blur()
  const saved = page.waitForResponse(response => response.request().method() === 'PATCH' && /\/methods\/1\/lines\/AL$/.test(response.url()))
  await page.locator('.spectral-actions').getByRole('button', { name: '确定', exact: true }).click()
  const response = await saved
  assert.equal(response.status(), 200)
  await expected(17)
  const after = await call(page, '/api/v1/methods/1')
  assert.equal(after.version.lines.find(line => line.id === 'AL').wavelength_nm, target.wavelength_nm)
  assert.deepEqual(after.version.conditions.angle_exposures, method.version.conditions.angle_exposures)
  assert.deepEqual(await call(page, '/api/v1/methods/1/lines?version=3'), published)
  check('已有谱线可保存为新版本，原发布版本及转角关联保持')

  await host.getByRole('button', { name: '增加谱线', exact: true }).click()
  await input('理论波长 (nm)').fill(String(target.wavelength_nm))
  await input('理论波长 (nm)').blur()
  await page.waitForFunction(() => document.querySelector('.spectral-editor-surface .detectability-card code')?.textContent === 'sample_line_turn_ambiguous')
  assert.equal(await page.locator('.spectral-actions').getByRole('button', { name: '确定', exact: true }).isDisabled(), true)
  assert.ok(requests.slice(-1).every(request => !request.line_id))
  check('新增谱线不借用已有标识，确有多转角歧义时继续禁止保存')
  await host.locator('.spectral-actions').getByRole('button', { name: '取消', exact: true }).click()
  await choose(target); await expected(17); await page.waitForTimeout(400)
  await card.scrollIntoViewIfNeeded()
  await page.screenshot({ path: path.join(output, 'line-turn-detection.png') })
  assert.equal(await theory.getAttribute('title'), `${target.wavelength_nm} nm`)
  assert.equal(await actual.inputValue(), String(target.actual_wavelength_nm))
  page.off('request', record)
  result.methodId = 1
  result.boundAngle = 17
  result.requestIdentities = requests.map(request => request.line_id ?? null)
}
