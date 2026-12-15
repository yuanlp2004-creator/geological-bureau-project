import assert from 'node:assert/strict'
import path from 'node:path'
import { call, openDeviceSettings } from './contract_browser_support.mjs'
import { readAlignmentCanvases } from './alignment_turn_workflow.mjs'

export async function checkSerialProfiles(page, result, output) {
  const before = await call(page, '/api/v1/devices/profiles')
  const created = await call(page, '/api/v1/devices/profiles', { name: '串口对中 QA', transport: 'serial', port: 256 })
  await call(page, '/api/v1/devices/current', { profile_id: created.id }, 'PUT')
  const portsPattern = '**/api/v1/devices/ports'
  await page.route(portsPattern, route => route.fulfill({ json: [255, 256].map(port => ({
    device: `COM${port}`, port, description: '测试串口', is_bluetooth: false,
  })) }))
  await page.reload()
  const settings = await openDeviceSettings(page)
  assert.equal(created.transport, 'serial')
  assert.equal(created.baud_rate, 460800)
  assert.equal(await settings.getByTestId('device-connection').count(), 0)
  assert.equal(await settings.getByRole('button', { name: /蓝牙配对|转角电机/ }).count(), 0)
  assert.ok((await call(page, '/api/v1/capabilities')).capabilities.every(module =>
    module.navigation_entries.every(entry => entry.key !== 'tools.device-connection')))
  const port = settings.getByRole('combobox', { name: '通讯口', exact: true })
  await port.locator('option[value="COM255"]').waitFor({ state: 'attached' })
  for (const number of [255, 256]) {
    const selected = page.waitForResponse(response => new URL(response.url()).pathname === '/api/v1/devices/port'
      && response.request().method() === 'PUT')
    await port.selectOption(`COM${number}`)
    const receipt = await selected
    assert.ok(receipt.ok(), await receipt.text())
    assert.deepEqual(receipt.request().postDataJSON(), { transport: 'serial', port: number })
    assert.equal((await call(page, '/api/v1/devices/current')).port, number)
  }
  const simulator = settings.getByLabel('模拟设备（用于测试）', { exact: true })
  await simulator.click()
  await page.waitForFunction(() => document.querySelector('.legacy-communication-row input[type="checkbox"]')?.checked
    && document.querySelector('.legacy-communication-row select[aria-label="通讯口"]')?.disabled)
  await simulator.click()
  await page.waitForFunction(() => !document.querySelector('.legacy-communication-row input[type="checkbox"]')?.checked
    && !document.querySelector('.legacy-communication-row select[aria-label="通讯口"]')?.disabled)
  assert.equal((await call(page, '/api/v1/devices/current')).id, created.id)
  await page.unroute(portsPattern)
  result.checks.push('设备连接直达通讯参数，无独立绑定区，可直接换 COM，退出模拟后恢复原串口档案')
  // Intercept before any real check can open a COM port.
  let requested = 0, unexpectedConnects = 0
  const pattern = `**/api/v1/devices/profiles/${created.id}/connection-test**`
  const connectPattern = '**/api/v1/devices/connect'
  await page.route(connectPattern, async route => {
    unexpectedConnects++
    await route.fulfill({ status: 409, json: { detail: 'Unexpected serial connect' } })
  })
  const failure = '验收注入：串口可打开但未收到有效CCD响应'
  await page.route(pattern, async route => {
    requested++
    await route.fulfill({status:409,contentType:'application/json',body:JSON.stringify({detail:{
      code:'device_connection_test_failed',message:failure,details:{connected:false}}})})
  })
  await page.getByRole('button', { name: '连接测试', exact: true }).click()
  const testFailure = page.getByRole('alertdialog', { name: '连接测试失败' })
  await testFailure.getByText(failure, { exact: true }).waitFor()
  await testFailure.getByRole('button', { name: '确定', exact: true }).click()
  assert.equal(requested, 1)
  await page.getByRole('tab', { name: '调试对中', exact: true }).click()
  const desk = page.getByRole('region', { name: '调试对中工作台' })
  const probe = page.waitForResponse(response => new URL(response.url()).pathname.endsWith(`/profiles/${created.id}/connection-test`))
  await desk.getByRole('button', { name: '连接诊断', exact: true }).click()
  assert.equal((await probe).status(), 409)
  const diagnosticFailure = page.getByRole('alertdialog', { name: '设备连接失败' })
  await diagnosticFailure.getByText(failure, { exact: true }).waitFor()
  await diagnosticFailure.getByRole('button', { name: '确定', exact: true }).click()
  await desk.getByRole('button', { name: '连接诊断', exact: true }).click({ trial: true })
  assert.equal(requested, 2)
  assert.equal(unexpectedConnects, 0)
  assert.equal((await call(page, '/api/v1/devices/diagnostics')).adapter.connected, false)
  assert.equal(await desk.getByRole('button', { name: '开始', exact: true }).isDisabled(), true)
  const plots = await desk.locator('canvas.alignment-canvas-layer').evaluateAll(readAlignmentCanvases)
  assert.equal(plots.length, 3)
  for (const plot of plots) {
    assert.equal(plot.pointCount, '0')
    assert.ok(plot.renderSeq > 0 && plot.backgroundPixels > 0 && plot.gridPixels > 0, JSON.stringify(plot))
    assert.equal(plot.otherPixels, 0, JSON.stringify(plot))
  }
  assert.equal(await desk.locator('svg .alignment-curve').count(), 0)
  assert.deepEqual((await call(page, '/api/v1/devices/profiles')).slice(0, before.length), before)
  result.checks.push('串口无有效 CCD 响应时设备未连接，调试启动保持禁用，三路 Canvas 只显示底色和网格，原档案及参数保持')
  await page.unroute(pattern)
  await page.unroute(connectPattern)
  await page.screenshot({ path: path.join(output, 'serial-profile.png') })
  await checkConnectionTestRecovery(page, result, created)
  return created
}

async function checkConnectionTestRecovery(page, result, profile) {
  const settings = await openDeviceSettings(page)
  const diagnosticsUrl = '/api/v1/devices/diagnostics'
  const idle = await call(page, diagnosticsUrl)
  const testId = 'failed-connection-test'
  const failure = { code: 'serial_stop_unconfirmed', message: '验收注入：结束回执不完整' }
  const recoverable = {
    ...idle,
    adapter: { ...idle.adapter, last_error: failure, connection_test_recovery: { id: testId, port: 'COM256', can_retry: true } },
    ownership: { state: 'stop_unconfirmed', owner: 'device-parameters', profile_id: profile.id, task_id: null,
      transport: 'serial', port: 'COM256', last_error: failure },
  }
  let pending = false
  const requests = []
  const disconnectPattern = '**/api/v1/devices/disconnect**'
  const retryPattern = '**/api/v1/devices/connection-test/retry-stop**'
  const connectionTestPattern = `**/api/v1/devices/profiles/${profile.id}/connection-test**`
  await page.route(`**${diagnosticsUrl}`, route => route.fulfill({ json: pending ? recoverable : idle }))
  await page.route(connectionTestPattern, async route => {
    pending = true
    await route.fulfill({ status: 409, json: { detail: failure } })
  })
  await page.route(retryPattern, async route => {
    const id = new URL(route.request().url()).searchParams.get('connection_test_id')
    requests.push(['retry', id])
    await route.fulfill({ status: 409, json: { detail: failure } })
  })
  await page.route(disconnectPattern, async route => {
    const id = new URL(route.request().url()).searchParams.get('confirmed_connection_test_id')
    requests.push(['confirm', id])
    assert.equal(id, testId)
    pending = false
    await route.fulfill({ json: { diagnostics: { ...idle.adapter,
      last_connection_test_stop: { id: testId, stop_confirmed_by: 'operator' } }, event: {} } })
  })
  try {
    const connectionTest = settings.getByRole('button', { name: '连接测试', exact: true })
    await connectionTest.click()
    const connectionFailure = page.getByRole('alertdialog', { name: '连接测试失败' })
    await connectionFailure.getByText(failure.message, { exact: true }).waitFor()
    await connectionFailure.getByRole('button', { name: '确定', exact: true }).click()
    const retry = settings.getByRole('button', { name: '重试停止', exact: true })
    await retry.waitFor()
    assert.equal(await connectionTest.isDisabled(), true)
    await retry.click()
    const retryFailure = page.getByRole('alertdialog', { name: '停机未确认' })
    await retryFailure.getByText(failure.message, { exact: true }).waitFor()
    await retryFailure.getByRole('button', { name: '确定', exact: true }).click()
    assert.deepEqual(requests, [['retry', testId]])
    assert.equal(await connectionTest.isDisabled(), true)

    const confirmStop = settings.getByRole('button', { name: '仪器已停，解除重连限制', exact: true })
    await confirmStop.click()
    assert.equal(await page.getByRole('alertdialog').count(), 0)
    await confirmStop.waitFor({ state: 'hidden' })
    await connectionTest.click({ trial: true })
    assert.deepEqual(requests, [['retry', testId], ['confirm', testId]])
    result.checks.push('停机未确认时连接测试禁用，停止重试失败后保持限制，单击仪器已停后只提交本次测试并恢复连接测试')
  } finally {
    await page.unroute(`**${diagnosticsUrl}`)
    await page.unroute(disconnectPattern)
    await page.unroute(retryPattern)
    await page.unroute(connectionTestPattern)
  }
}
