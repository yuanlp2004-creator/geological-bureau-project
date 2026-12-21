import assert from 'node:assert/strict'
import { waitForSpectrumInk } from './legacy_desk_test_support.mjs'
import { readFile } from 'node:fs/promises'
import path from 'node:path'
import { call, navigate, setWorkspaceTheme } from './contract_browser_support.mjs'

const base = '/api/v1/acquisitions/tasks'
const button = (host, name) => host.getByRole('button', { name, exact: true })
const post = pathname => request => new URL(request.url()).pathname === pathname && request.method() === 'POST'

async function command(page, host, task, label, action, root = base) {
  const match = post(`${root}/${task.id}/${action}`)
  const response = page.waitForResponse(reply => match(reply.request()), { timeout: 10000 })
  await button(host, label).click()
  const reply = await response
  assert.equal(reply.status(), 200, await reply.text())
  return reply.json()
}

// Hold a real simulator response. A control command must wait behind the pending
// frame, then execute exactly once, even if the user clicked before the reply.
async function interruptFrame(page, host, task, stop = false, root = base) {
  const endpoint = `${root}/${task.id}`
  const action = stop ? 'stop' : 'pause'
  const state = stop ? 'stopped' : 'paused'
  const label = stop ? '停止摄谱' : '暂停摄谱'
  let release
  const held = new Promise(resolve => { release = resolve })
  const writes = []
  const observe = r => { if (r.method() === 'POST') writes.push(new URL(r.url()).pathname) }
  const delayed = async route => {
    const response = await route.fetch()
    await held
    await route.fulfill({ response })
  }
  const pattern = url => url.pathname === endpoint + '/step'
  await page.route(pattern, delayed, { times: 1 })
  page.on('request', observe)
  try {
    const first = page.waitForRequest(post(endpoint + '/step'), { timeout: 10000 })
    await command(page, host, task, '试样摄谱', 'start', root)
    await first
    assert.equal(await button(host, '结束').isDisabled(), true)
    const received = page.waitForResponse(r => post(endpoint + '/' + action)(r.request()), { timeout: 10000 })
    await button(host, label).click()
    await page.waitForTimeout(120)
    assert.deepEqual(writes, [endpoint + '/start', endpoint + '/step'])
    release()
    const response = await received
    assert.equal(response.status(), 200, await response.text())
    assert.equal((await response.json()).status, state)
    await host.locator(`.legacy-capture-desk[data-status="${state}"]`).waitFor({ timeout: 5000 })
    await page.waitForTimeout(1150)
    assert.deepEqual(writes, [endpoint + '/start', endpoint + '/step', endpoint + '/' + action])
    assert.equal((await call(page, endpoint)).status, state)
  } finally {
    release()
    page.off('request', observe)
    await page.unroute(pattern, delayed)
  }
}

async function complete(page, host, task) {
  await interruptFrame(page, host, task)
  const resumed = await command(page, host, task, '继续摄谱', 'resume')
  assert.equal(resumed.id, task.id)
  await host.locator('.legacy-capture-desk[data-status="completed"]').waitFor({ timeout: 20000 })
  const current = await call(page, `${base}/${task.id}`)
  assert.equal(current.status, 'completed')
  assert.ok(current.result_sha256)
  await waitForSpectrumInk(host)
  return current
}

// The server has already resumed, while the desk still shows the last paused frame.
// Stop is enabled throughout this window. Repeated clicks express a single intent.
async function interruptResume(page, host, task, responseLost) {
  const root = '/api/v1/dispersion/tasks'
  const endpoint = `${root}/${task.id}`
  await interruptFrame(page, host, task, false, root)
  let release
  const held = new Promise(resolve => { release = resolve })
  const writes = []
  const observe = request => { if (request.method() === 'POST') writes.push(new URL(request.url()).pathname) }
  const pattern = url => url.pathname === endpoint + '/resume'
  const delayed = async route => {
    const response = await route.fetch()
    await held
    if (responseLost) await route.fulfill({ status: 502, body: 'simulated lost resume receipt' })
    else await route.fulfill({ response })
  }
  await page.route(pattern, delayed, { times: 1 })
  page.on('request', observe)
  try {
    const sent = page.waitForRequest(post(endpoint + '/resume'), { timeout: 5000 })
    await button(host, '继续摄谱').click()
    await sent
    for (let i = 0; i < 50 && (await call(page, endpoint)).status === 'paused'; i++) await page.waitForTimeout(50)
    const running = await call(page, endpoint)
    assert.ok(['countdown', 'pre_excitation', 'burn', 'dark'].includes(running.status), running.status)
    const stop = button(host, '停止摄谱')
    assert.equal(await stop.isEnabled(), true)
    await stop.click()
    await stop.click()
    await page.waitForTimeout(100)
    assert.deepEqual(writes, [endpoint + '/resume'])
    const responses = Promise.all(['resume', 'stop'].map(action =>
      page.waitForResponse(response => post(endpoint + '/' + action)(response.request()), { timeout: 4000 })))
    release()
    const [resume, response] = await responses
    assert.equal(resume.status(), responseLost ? 502 : 200)
    assert.equal(response.status(), 200, await response.text())
    assert.equal((await response.json()).status, 'stopped')
    await host.locator('.legacy-capture-desk[data-status="stopped"]').waitFor({ timeout: 5000 })
    await page.waitForTimeout(1150)
    assert.deepEqual(writes, [endpoint + '/resume', endpoint + '/stop'])
    assert.equal((await call(page, endpoint)).status, 'stopped')
  } finally {
    release()
    page.off('request', observe)
    await page.unroute(pattern, delayed)
  }
}

async function delayedSampleOptions(page, host) {
  const endpoint = '/api/v1/acquisitions/options'
  const editor = page.getByRole('dialog', { name: '预录样号', exact: true })
  const open = button(host, '录入样品编号')
  await open.click()
  const prior = await call(page, endpoint)
  let release
  const held = new Promise(resolve => { release = resolve })
  const pattern = url => url.pathname === endpoint
  const delayed = async route => {
    await held
    await route.fulfill({ json: prior })
  }
  await page.route(pattern, delayed, { times: 1 })
  try {
    const cancelled = page.waitForRequest(request => pattern(new URL(request.url())), { timeout: 5000 })
    await button(editor, '关闭').click()
    const pending = await cancelled
    const next = await call(page, '/api/v1/sample-queues', { name: '重开待测表', items: [{ pre_name: 'Q-02', repeats: 2 }] })
    await open.click()
    await editor.locator('.queue-context-controls select').first().selectOption(String(next.id))
    await button(editor, '确认').click()
    await editor.waitFor({ state: 'hidden' })
    const selection = host.getByLabel('样品编号', { exact: true })
    const selected = `queue:${next.items[0].id}`
    assert.equal(await selection.inputValue(), selected)
    const received = page.waitForResponse(response => response.request() === pending, { timeout: 5000 })
    release()
    assert.equal((await received).status(), 200)
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
    assert.equal(await selection.inputValue(), selected)
    assert.equal(await host.getByLabel('重复摄谱', { exact: true }).inputValue(), '2')
  } finally {
    release()
    await page.unroute(pattern, delayed)
  }
}

async function delayedDispersionCoordinate(page) {
  const base = '/api/v1/dispersion/tasks'
  let task = await call(page, base, { name: '色散定位顺序', ccd_indices: [0],
    frame_count: 1, dark_frame_count: 0, pre_excitation_seconds: 0 })
  assert.equal(task.profile.transport, 'simulator')
  const endpoint = `${base}/${task.id}`
  task = await call(page, endpoint + '/start', {})
  for (let i = 0; i < 10 && task.status !== 'completed'; i++) task = await call(page, endpoint + '/step', {})
  assert.equal(task.status, 'completed')
  const selector = '[data-testid="dispersion-page"][data-view="curve"]'
  await navigate(page, 'analysis-tests', '色散曲线', selector)
  const host = page.locator(selector)
  const row = host.locator('.dispersion-task-list tr').filter({ hasText: task.name })
  await row.getByRole('button').click({ timeout: 5000 })
  await row.and(host.locator('tr[aria-selected="true"]')).waitFor({ timeout: 5000 })
  await waitForSpectrumInk(host)
  const input = host.getByLabel('定位谱线', { exact: true })
  const readout = host.getByLabel('谱图同步读数', { exact: true })
  const locate = async value => { await input.fill(value); await input.press('Enter') }
  const pattern = url => url.pathname === endpoint + '/coordinate' && url.searchParams.get('wavelength_nm') === '253.65'
  let release
  const held = new Promise(resolve => { release = resolve })
  const delayed = async route => {
    const response = await route.fetch()
    await held
    await route.fulfill({ response })
  }
  await page.route(pattern, delayed, { times: 1 })
  try {
    const pending = page.waitForRequest(request => pattern(new URL(request.url())), { timeout: 5000 })
    await locate('253.65')
    await pending
    await locate('1,101')
    const target = /坐标：101 .*已锁定/
    await readout.filter({ hasText: target }).waitFor({ timeout: 5000 })
    const received = page.waitForResponse(response => pattern(new URL(response.url())), { timeout: 5000 })
    release()
    const response = await received
    assert.equal(response.status(), 200, await response.text())
    assert.notEqual((await response.json()).point_index, 100)
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
    assert.match(await readout.textContent(), target)
    const added = page.waitForResponse(reply => post(endpoint + '/line-points')(reply.request()))
    await button(host, '增加谱线').click()
    const responseLine = await added
    assert.equal(responseLine.status(), 201)
    const line = await responseLine.json()
    assert.equal(line.ccd_index, 0)
    assert.equal(line.located_position, 100)
    await host.locator(`tr[data-line-id="${line.id}"]`).getByText('101.00', { exact: true }).waitFor()
    await host.locator(`[data-marker-key="${line.id}-located"][data-marker-position="101"]`).waitFor({ state: 'attached' })
  } finally {
    release()
    await page.unroute(pattern, delayed)
  }
}

// 同一隔离库中验证两个入口、历史记录、任务控制与延迟响应归属。
export async function checkAcquisitionSplit(page, checks, output) {
  const adminToken = await page.evaluate(() => sessionStorage.getItem('geospectrum.token'))
  // The current method now belongs to the workspace. Test its absence before opening one.
  const roles = await call(page, '/api/v1/roles')
  const role = roles.find((role) => role.name === 'read_only_auditor')
  await call(page, '/api/v1/users', { username: 'split-viewer', password: 'split-viewer-password', role_ids: [role.id] })
  const login = await call(page, '/api/v1/auth/login', { username: 'split-viewer', password: 'split-viewer-password' })
  await page.evaluate((token) => sessionStorage.setItem('geospectrum.token', token), login.access_token)
  await page.reload(); await page.locator('[data-navigation-group="analysis-tests"]').waitFor()
  const trigger = page.locator('[data-navigation-group="analysis-tests"]')
  await trigger.focus(); await trigger.press('ArrowRight')
  for (const label of ['样品摄谱', '蒸发摄谱']) {
    const entry = page.getByRole('menuitem', { name: label })
    assert.equal(await entry.getAttribute('aria-disabled'), 'true')
    assert.equal(await entry.getAttribute('title'), '请先选择已发布的当前方法')
  }
  const identity = await call(page, '/api/v1/auth/me')
  assert.ok(identity.permissions.includes('acquisition.read'))
  assert.ok(!identity.permissions.includes('acquisition.write') && !identity.permissions.includes('acquisition.execute'))
  checks.push('只读角色可见两个入口；无当前方法时禁用，既有采集读写权限边界保持')
  await page.evaluate((token) => sessionStorage.setItem('geospectrum.token', token), adminToken)
  await page.reload()
  await page.getByTestId('workspace').waitFor()
  const profiles = await call(page, '/api/v1/devices/profiles')
  const simulator = profiles.find(profile => profile.transport === 'simulator')
  await call(page, '/api/v1/devices/current', { profile_id: simulator.id }, 'PUT')
  const queue = await call(page, '/api/v1/sample-queues', { name: '拆分工作台队列', items: [{ pre_name: 'U002', repeats: 1 }] })
  await call(page, '/api/v1/sample-queues/current', { queue_id: queue.id }, 'PUT')
  const method = await call(page, '/api/v1/methods', { name: '摄谱拆分检查方法', conditions: {
    exposure_mode: 'line_interval', selected_ccds: [0], frame_count: 2, dark_frame_count: 0,
    pre_excitation_seconds: 1, sampling_period_seconds: 1,
    angle_exposures: [{ angle_deg: 0, storage_mode: 'averaged', start_frame: 1, end_frame: 2 }]
  } })
  const line = JSON.parse(await readFile(path.join(process.cwd(), 'tests/fixtures/station17-line.json'), 'utf8'))
  await call(page, `/api/v1/methods/${method.id}/lines`, line)
  const published = await call(page, `/api/v1/methods/${method.id}/publish`, {})
  await call(page, '/api/v1/methods/current', { method_id: method.id })
  const oldSample = await call(page, '/api/v1/acquisitions/tasks', {
    name: '拆分前样品记录', method_id: method.id, sample_name: 'U001', task_kind: 'sample',
  })
  const oldEvaporation = await call(page, '/api/v1/acquisitions/tasks', {
    name: '拆分前蒸发记录', task_kind: 'evaporation', device_profile_id: simulator.id, burn_frame_count: 4,
  })
  await page.reload()
  await page.locator('[data-navigation-group="analysis-tests"]').waitFor()
  const go = async (kind) => {
    await navigate(page, 'analysis-tests', kind === 'sample' ? '样品摄谱' : '蒸发摄谱',
      `[data-testid="${kind}-acquisition-page"]`)
    const host = page.getByTestId(`${kind}-acquisition-page`)
    await host.locator('.spectroscopy-task-list .task-open').first().waitFor()
    assert.equal(await host.getByLabel('任务类型').count(), 0)
    return host
  }
  const open = async host => {
    await button(page, '新建任务').click()
    const dialog = host.getByRole('dialog')
    await dialog.waitFor()
    assert.equal(await dialog.getByLabel('任务类型').count(), 0)
    return dialog
  }
  const fill = async (form, label, value) => {
    const input = form.locator('label.field').filter({ has: page.getByText(label, { exact: true }) }).locator('input')
    await input.fill(String(value)); await input.blur()
  }
  const create = async (dialog, kind) => {
    const match = post(`/api/v1/acquisitions/${kind}-sessions`)
    const pending = page.waitForResponse(reply => match(reply.request()), { timeout: 10000 })
    await button(dialog, '确定').click()
    const response = await pending
    assert.equal(response.status(), 201, await response.text())
    const task = await response.json()
    assert.equal(task.profile.transport, 'simulator')
    assert.equal(task.status, 'draft')
    assert.equal(task.task_kind, kind)
    assert.equal(task.storage_mode, 'full_interval')
    assert.equal(task.method_id, method.id)
    assert.equal(task.method_version, published.current_version)
    return task
  }

  let host = await go('sample')
  await host.locator('.spectroscopy-task-list').getByText(oldSample.name, { exact: true }).waitFor()
  assert.equal(await host.locator('.spectroscopy-task-list').getByText(oldEvaporation.name, { exact: true }).count(), 0)
  let dialog = await open(host)
  assert.equal(await dialog.getByLabel('保存模式').count(), 0)
  await fill(dialog, '样品摄谱编号', '')
  assert.equal(await button(dialog, '确定').isDisabled(), true)
  await fill(dialog, '样品摄谱编号', '独立样品摄谱')
  const sample = await create(dialog, 'sample')
  assert.equal(sample.sample_name, 'U002')
  assert.equal(sample.queue_id, queue.id)
  assert.equal(sample.burn_frame_count, 2)
  assert.equal(sample.dark_frame_count, 0)
  await button(host, '测量观察').waitFor()
  const sampleResult = await complete(page, host, sample)
  assert.equal(sampleResult.samples[0].bands[0].storage_mode, 'full_interval')
  await host.getByRole('heading', { name: '全时样品', exact: true }).waitFor()
  assert.equal(await host.getByRole('heading', { name: '全时采集区间', exact: true }).count(), 0)
  checks.push('样品入口保留历史记录，区间曝光自动全时保存，空编号禁用，延迟帧后暂停再继续，保存谱带可见')
  if (output) await page.screenshot({ path: path.join(output, 'sample-light.png') })
  await delayedSampleOptions(page, host)
  checks.push('重开样号表确认新队列后，旧的关闭刷新不得覆盖待测样号或重复次数')
  await button(host, '结束').click()

  host = await go('evaporation')
  await host.locator('.spectroscopy-task-list').getByText(oldEvaporation.name, { exact: true }).waitFor()
  assert.equal(await host.locator('.spectroscopy-task-list').getByText(sample.name, { exact: true }).count(), 0)
  dialog = await open(host)
  for (const label of ['已发布方法版本', '样品队列', '样品类型', '保存模式', '重复次数', '样号来源'])
    assert.equal(await dialog.getByText(label, { exact: true }).count(), 0)
  await fill(dialog, '蒸发曲线名', '独立蒸发实验')
  await fill(dialog, '采样次数', '')
  const writes = []
  const record = r => { if (r.method() === 'POST') writes.push(r.url()) }
  page.on('request', record)
  try {
    await button(dialog, '确定').click()
    assert.equal(await dialog.locator('[data-numeric-input]:invalid').count(), 1)
    assert.deepEqual(writes, [], '非法数值不得提交任务')
  } finally { page.off('request', record) }
  await fill(dialog, '采样次数', 3)
  await fill(dialog, '空白次数', 0)
  await fill(dialog, '预激时间（秒）', 1)
  await fill(dialog, '采样周期（秒）', 1)
  const evaporation = await create(dialog, 'evaporation')
  assert.equal(evaporation.repeat_count, 1)
  assert.equal(evaporation.queue_id, null)
  assert.equal(evaporation.burn_frame_count, 3)
  assert.equal(evaporation.capture_turn.angle_deg, 0)
  assert.equal(await button(host, '测量观察').count(), 0)
  assert.equal(await button(host, '录入样品编号').count(), 0)
  const finished = await complete(page, host, evaporation)
  assert.equal(await button(host, '标记区间').count(), 0)
  const frames = await call(page, `${base}/${evaporation.id}/frames`)
  assert.equal(frames.length, finished.ccd_indices.length * 3)
  assert.equal(finished.burn_frames_captured, 3)
  assert.equal(finished.dark_frames_captured, 0)
  checks.push('蒸发入口沿用方法布局，独立设置采样次数，非法输入零写入，暂停恢复后保存单次全时帧，无手工标记或样品操作')
  if (output) await page.screenshot({ path: path.join(output, 'evaporation-light.png') })
  await button(host, '结束').click()
  await host.locator(`[data-task-id="${oldEvaporation.id}"] .task-open`).click()
  await interruptFrame(page, host, oldEvaporation, true)
  assert.equal((await call(page, `${base}/${sample.id}`)).result_sha256, sampleResult.result_sha256)
  assert.equal((await call(page, `${base}/${evaporation.id}`)).result_sha256, finished.result_sha256)
  await button(host, '结束').click()
  checks.push('延迟帧后停止仅发送一次，不再推进，也未改动其他样品和蒸发任务的结果')

  host = await go('sample')
  await page.evaluate(() => { window.__splitSampleRoot = document.querySelector('[data-testid="sample-acquisition-page"]') })
  host = await go('evaporation')
  await host.locator('.spectroscopy-task-list td').filter({ hasText: evaporation.name }).waitFor()
  assert.equal(await host.locator('.spectroscopy-task-list').getByText(sample.name, { exact: true }).count(), 0)
  host = await go('sample')
  assert.equal(await page.evaluate(() => window.__splitSampleRoot === document.querySelector('[data-testid="sample-acquisition-page"]')), true)
  await host.locator('.spectroscopy-task-list td').filter({ hasText: sample.name }).waitFor()
  assert.equal(await host.locator('.spectroscopy-task-list').getByText(evaporation.name, { exact: true }).count(), 0)
  checks.push('两个任务列表独立，共用工作台切换保留各自实例，不污染另一业务模式')

  const dispersion = await call(page, '/api/v1/dispersion/capture-sessions', {
    name: '色散停机隔离', frame_count: 4, dark_frame_count: 0, pre_excitation_seconds: 1, sampling_period_seconds: 1
  })
  assert.equal(dispersion.profile.transport, 'simulator')
  const resumeCases = []
  for (const responseLost of [false, true]) {
    const task = await call(page, '/api/v1/dispersion/capture-sessions', {
      name: responseLost ? '色散恢复响应丢失' : '色散恢复在途停机',
      frame_count: 6, dark_frame_count: 0, pre_excitation_seconds: 1, sampling_period_seconds: 1
    })
    assert.equal(task.profile.transport, 'simulator')
    resumeCases.push({ task, responseLost })
  }
  await navigate(page, 'analysis-tests', '色散摄谱', '[data-testid="dispersion-page"]')
  host = page.getByTestId('dispersion-page')
  await host.locator(`[data-task-id="${dispersion.id}"] .task-open`).click()
  await interruptFrame(page, host, dispersion, true, '/api/v1/dispersion/tasks')
  await button(host, '结束').click()
  checks.push('色散模拟摄谱停止等待当前帧，停机后不再自动推进')
  for (const { task, responseLost } of resumeCases) {
    await host.locator(`[data-task-id="${task.id}"] .task-open`).click()
    await interruptResume(page, host, task, responseLost)
    await button(host, '结束').click()
    checks.push(`色散模拟摄谱继续响应${responseLost ? '丢失' : '延迟'}时接受停止，重复点击只发送一次停止，不再推进`)
  }

  await delayedDispersionCoordinate(page)
  checks.push('色散曲线延迟波长定位响应不得覆盖新锁定的 CCD 点位')

  const viewport = page.viewportSize()
  const originalTheme = await page.evaluate(() => document.documentElement.dataset.theme)
  await setWorkspaceTheme(page, 'dark')
  await page.setViewportSize({ width: 1060, height: 800 })
  const checkLayout = async density => {
    for (const kind of ['sample', 'evaporation']) {
      await go(kind)
      assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), 'dark')
      assert.equal(await page.evaluate(() => document.documentElement.dataset.density), density)
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth
        && document.body.scrollWidth <= document.documentElement.clientWidth), true)
      if (output) await page.screenshot({ path: path.join(output, `${kind}-dark-${density}.png`) })
    }
  }
  await checkLayout('comfortable')
  // The current API fixes density at comfortable. Exercise the legacy compact
  // presentation with a read-only fixture and verify the actual DOM in both modes.
  const compact = async route => {
    const response = await route.fetch()
    const settings = await response.json()
    settings.display.density = 'compact'
    await route.fulfill({ response, json: settings })
  }
  await page.route('**/api/v1/settings', compact)
  try {
    await page.reload()
    await checkLayout('compact')
  } finally {
    await page.unroute('**/api/v1/settings', compact)
    await page.setViewportSize(viewport)
    await setWorkspaceTheme(page, originalTheme)
  }
  checks.push('两个页面在暗色 1060 宽窗口无横向溢出，复核默认密度与旧版紧凑响应夹具')
  // The standard auditor cannot read the current method. Give a second test account
  // just enough additional read access to check the disabled capture controls.
  const reader = await call(page, '/api/v1/roles', { name: 'split-method-reader', permission_keys: ['methods.read'] })
  const user = { username: 'split-reader', password: 'split-reader-password' }
  await call(page, '/api/v1/users', { ...user, role_ids: [role.id, reader.id] })
  const readerLogin = await call(page, '/api/v1/auth/login', user)
  await page.evaluate(token => sessionStorage.setItem('geospectrum.token', token), readerLogin.access_token)
  await page.reload()
  for (const kind of ['sample', 'evaporation']) {
    host = await go(kind)
    assert.equal(await button(page, '新建任务').isDisabled(), true)
    assert.equal(await host.locator('.task-delete').count(), 0)
  }
  checks.push('只读角色在已有方法时可浏览两个列表，无新建或删除权限')
  await page.evaluate(token => sessionStorage.setItem('geospectrum.token', token), adminToken)
  await page.reload()
}
