import assert from 'node:assert/strict'
import { call, navigate, openDeviceSettings } from './contract_browser_support.mjs'

export async function checkFormFeedback(page, checks) {
  const manifest = await call(page, '/api/v1/capabilities')
  const entries = manifest.capabilities.flatMap(capability => capability.navigation_entries)
  const open = async (key, selector) => {
    const entry = entries.find(item => item.page === key)
    assert.ok(entry, key)
    await navigate(page, entry.group, entry.label, selector)
  }
  const expectAlert = async (host, message, field) => {
    const alert = host.getByRole('alert').filter({ hasText: message })
    await alert.waitFor()
    assert.equal(await alert.count(), 1)
    assert.equal(await field.getAttribute('aria-invalid'), 'true')
    assert.ok((await field.getAttribute('aria-describedby')).split(' ').includes(await alert.getAttribute('id')))
    assert.equal(await host.getByRole('button', { name: '定位', exact: true }).count(), 0)
    assert.equal(await field.evaluate(node => getComputedStyle(node).outlineStyle), 'solid')
    return alert
  }

  const user = await call(page, '/api/v1/auth/me')
  await open('users', '.auth-page')
  await page.getByRole('button', { name: '创建用户', exact: true }).click()
  const users = page.locator('.user-create-form')
  const username = users.getByLabel('用户名', { exact: true })
  const password = users.getByLabel('初始密码', { exact: true })
  await username.fill(user.username)
  await password.fill('isolated-form-test')
  const duplicate = page.waitForResponse(response => /\/api\/v1\/users$/.test(response.url()) && response.request().method() === 'POST')
  await users.getByRole('button', { name: '创建用户', exact: true }).click()
  assert.equal((await duplicate).status(), 409)
  const userNotice = await expectAlert(users, '用户名已存在', username)
  assert.notEqual(await password.getAttribute('aria-invalid'), 'true')
  await username.fill(`form-feedback-${Date.now()}`)
  await userNotice.waitFor({ state: 'hidden' })
  assert.notEqual(await username.getAttribute('aria-invalid'), 'true')
  const created = page.waitForResponse(response => /\/api\/v1\/users$/.test(response.url()) && response.request().method() === 'POST')
  await users.getByRole('button', { name: '创建用户', exact: true }).click()
  assert.ok((await created).ok())
  checks.push('真实用户名冲突显示简短原因，仅标用户名，修正后成功创建')

  if (!(await call(page, '/api/v1/methods/current')).method_id) {
    const method = await call(page, '/api/v1/methods', { name: '提示复核方法' })
    await call(page, `/api/v1/methods/${method.id}/save`, { expected_latest_version: method.latest_version })
    await call(page, `/api/v1/methods/${method.id}/open`, {})
    await page.reload()
    await page.locator('.app-shell').waitFor()
  }
  await open('samples', '.sample-entry-form')
  const samples = page.locator('.sample-entry-form')
  const sampleName = samples.getByLabel('样品名', { exact: true })
  await sampleName.fill('A1234567890123456789012345')
  const longName = page.waitForResponse(response => /\/api\/v1\/sample-queues(?:\/\d+)?$/.test(response.url()) &&
    ['POST', 'PATCH', 'PUT'].includes(response.request().method()))
  await samples.getByRole('button', { name: /创建队列|添加样品/ }).click()
  assert.equal((await longName).status(), 422)
  const sampleNotice = await expectAlert(samples.locator('..'), /样号超过|样品名超过/, sampleName)
  await sampleName.fill('A0001')
  await sampleNotice.waitFor({ state: 'hidden' })
  checks.push('真实样号超长标出样品名，修改后清除标记')

  const keepDraft = async () => {
    const menu = page.locator('[data-navigation-group="data"]')
    await menu.focus()
    await menu.press('ArrowRight')
    await page.getByRole('menuitem', { name: /^重新计算/ }).click()
    const prompt = page.getByRole('alertdialog', { name: '放弃未保存的修改' })
    await prompt.getByRole('button', { name: '继续编辑' }).click()
    await prompt.waitFor({ state: 'hidden' })
  }
  await keepDraft()
  assert.equal(await sampleName.inputValue(), 'A0001')
  await sampleName.press('Enter')
  const cell = page.getByRole('button', { name: '样品 1：A0001', exact: true })
  await cell.dblclick()
  const edit = page.getByLabel('修改样号 1', { exact: true })
  await edit.fill('DRAFT')
  await keepDraft()
  assert.equal(await edit.inputValue(), 'DRAFT')
  await edit.press('Escape')
  assert.equal(await sampleName.inputValue(), 'A0002')
  await openDeviceSettings(page)
  checks.push('独立样号页离开前保护手输号和表格草稿，自动预测号不拦截导航')
  const software = page.locator('.software-parameter-form')
  const darkTime = software.getByLabel('空白传输时间（秒）', { exact: true })
  const settings = /\/api\/v1\/settings$/
  const rejectRange = async route => {
    if (route.request().method() !== 'PATCH') return route.continue()
    const body = route.request().postDataJSON()
    body.analysis.dark_round_time_seconds = 99
    await route.continue({ postData: JSON.stringify(body) })
  }
  await page.route(settings, rejectRange)
  try {
    const rejected = page.waitForResponse(response => settings.test(response.url()) && response.request().method() === 'PATCH')
    await page.getByRole('button', { name: '保存软件参数', exact: true }).click()
    const response = await rejected
    assert.equal(response.status(), 422)
    const { detail } = await response.json()
    assert.equal(detail.code, 'request_validation_failed')
    assert.equal(detail.errors[0].field, 'analysis.dark_round_time_seconds')
    await expectAlert(software, '数值超出允许范围', darkTime)
    assert.notEqual(await software.getByLabel('暂停等待时间（ms）').getAttribute('aria-invalid'), 'true')
  } finally { await page.unroute(settings, rejectRange) }
  const saved = page.waitForResponse(response => settings.test(response.url()) && response.request().method() === 'PATCH')
  await page.getByRole('button', { name: '保存软件参数', exact: true }).click()
  assert.ok((await saved).ok())
  await software.getByRole('alert').waitFor({ state: 'hidden' })
  checks.push('真实结构化 422 的嵌套路径标出空白传输时间，正常保存清除提示')

  const unavailable = route => route.request().method() === 'PATCH'
    ? route.fulfill({ status: 409, json: { detail: { code: 'settings_busy', message: '软件参数正在更新' } } })
    : route.continue()
  await page.route(settings, unavailable)
  try {
    await page.getByRole('button', { name: '保存软件参数', exact: true }).click()
    await software.getByRole('alert').filter({ hasText: '软件参数正在更新' }).waitFor()
    assert.equal(await software.locator('[aria-invalid="true"]').count(), 0)
    assert.equal(await software.getByRole('button', { name: '定位', exact: true }).count(), 0)
    await software.getByRole('button', { name: '关闭错误提示', exact: true }).click()
    await software.getByRole('alert').waitFor({ state: 'hidden' })
  } finally { await page.unroute(settings, unavailable) }
  checks.push('操作级失败保留简短原因和关闭入口，页面未标记无关字段')

  await open('maintenance', '.maintenance-page')
  const maintenance = page.locator('.maintenance-page')
  const directory = maintenance.getByLabel('备份目录', { exact: true })
  await directory.fill('')
  await maintenance.getByRole('button', { name: '创建备份', exact: true }).click()
  const backupNotice = await expectAlert(maintenance, '请选择备份目录', directory)
  await directory.fill('backups')
  await backupNotice.waitFor({ state: 'hidden' })
  checks.push('维护表单直接标出空备份目录，无需提交到后端')

  const backups = '/api/v1/backups'
  const initialCount = (await call(page, backups)).length
  let requests = 0
  const delayed = async route => {
    if (route.request().method() !== 'POST') return route.continue()
    const response = await route.fetch()
    assert.equal(response.status(), 200)
    if (++requests === 1) {
      await new Promise(resolve => setTimeout(resolve, 8500))
      await route.fulfill({ response })
    } else await route.abort()
  }
  await page.route('**' + backups, delayed)
  try {
    const create = maintenance.getByRole('button', { name: '创建备份', exact: true })
    await create.click()
    await maintenance.locator('.maintenance-row').nth(initialCount).waitFor()
    assert.equal(await maintenance.getByRole('alert').count(), 0)
    await create.click()
    await maintenance.getByRole('alert').filter({ hasText: '未能确认操作结果' }).waitFor()
    const statusPath = '**/api/v1/maintenance/status'
    const failStatus = route => route.fulfill({ status: 503, json: { detail: '读取维护状态失败' } })
    await page.route(statusPath, failStatus)
    try {
      await maintenance.getByRole('button', { name: '刷新', exact: true }).click()
      await maintenance.getByText('无法读取备份记录，请刷新重试', { exact: true }).waitFor()
      assert.equal(await maintenance.locator('.maintenance-health').innerText(), '状态未知')
      assert.equal(await maintenance.getByText('尚无备份记录', { exact: true }).count(), 0)
      assert.ok(await maintenance.getByRole('alert').filter({ hasText: '未能确认操作结果' }).isVisible())
    } finally { await page.unroute(statusPath, failStatus) }
    await maintenance.getByRole('button', { name: '刷新', exact: true }).click()
    await maintenance.locator('.maintenance-row').nth(initialCount + 1).waitFor()
    await maintenance.getByRole('alert').waitFor({ state: 'hidden' })
    assert.equal(requests, 2)
    assert.equal((await call(page, backups)).length, initialCount + 2)
  } finally { await page.unroute('**' + backups, delayed) }
  checks.push('备份超过 8 秒可正常完成，回执丢失不重复提交，刷新失败标明未知，核对成功后才清除提示')
}
