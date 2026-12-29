import assert from 'node:assert/strict'
import path from 'node:path'
import { call, navigate, setWorkspaceTheme } from './contract_browser_support.mjs'

// 在隔离浏览器或冻结 QA 桌面上验证同一条角色授权主流程。
export async function checkUsersRoles(page, fixture, result, output) {
  // Model old accounts through the compatibility API before opening the desktop page.
  const legacy = await call(page, '/api/v1/roles', {name: '专项只读复核', permission_keys: ['users.read', 'reports.read']})
  const password = 'QaTest-2026!'
  await call(page, '/api/v1/users', {username: 'legacy_qa', password, role_ids: [legacy.id]})
  const rolesBefore = await call(page, '/api/v1/roles')
  const accounts = await call(page, '/api/v1/users')
  const assigned = new Set(accounts.flatMap(item => item.role_ids))
  const displayedCount = rolesBefore.filter(role => role.built_in || assigned.has(role.id)).length
  const roleWrites = []
  page.on('request', request => {
    if (/\/api\/v1\/roles(\/\d+)?$/.test(request.url()) && ['POST', 'PATCH'].includes(request.method())) roleWrites.push(request.url())
  })
  const manifest = await call(page, '/api/v1/capabilities')
  const entry = manifest.capabilities.flatMap(item => item.navigation_entries || []).find(item => item.page === 'users')
  const go = () => navigate(page, entry.group, entry.label, '.auth-page')
  const sorted = values => [...new Set(values)].sort()
  const analyst = rolesBefore.find(role => role.name === 'analyst')
  const role = rolesBefore.find(role => role.name === 'read_only_auditor')
  await go()
  await page.getByRole('button', { name: '刷新', exact: true }).waitFor()
  await page.waitForFunction(count => document.querySelectorAll('.auth-role-card').length === count, displayedCount)
  assert.equal(await page.locator('.auth-page .disclosure-toggle').count(), 0)
  assert.equal(await page.getByRole('button', { name: '查阅角色与权限' }).count(), 0)
  assert.equal(await page.getByRole('button', { name: '自定义角色' }).count(), 0)
  assert.equal(await page.locator('.permission-picker,.role-create-form,[data-permission-key]').count(), 0)
  assert.equal(await page.locator('.auth-role-details [title="roles.write"], .auth-role-details [title="audit.read"]').count(), 0)
  const history = page.locator('[data-role-name="专项只读复核"]')
  await history.getByText('查看权限明细').click()
  assert.equal(await history.getByText('用户管理：查看').isVisible(), true)
  await history.getByText('查看权限明细').click()
  result.checks.push('Historical roles are readable, with no desktop role editor or permission picker')

  // Density is fixed by the settings service. Use the live per-user theme control.
  const density = 'comfortable'
  for (const [theme, width] of [
    ['light', 1440], ['dark', 1060], ['light', 1060], ['dark', 1440]
  ]) {
    if (process.env.QA_CDP) {
      await page.evaluate(width => window.__TAURI__.core.invoke('plugin:window|set_size', { value: { Logical: { width, height: 1000 } } }), width)
      await page.waitForFunction(width => Math.abs(innerWidth - width) < 2, width)
    } else await page.setViewportSize({ width, height: 1000 })
    await setWorkspaceTheme(page, theme)
    const reloaded = page.waitForEvent('domcontentloaded')
    await page.getByRole('button', { name: '刷新页面', exact: true }).click()
    await reloaded
    await page.waitForFunction(count => document.querySelectorAll('.auth-role-card').length === count, displayedCount)
    await page.waitForFunction(({ theme, density }) => document.documentElement.dataset.theme === theme
      && document.querySelector('.app-shell')?.dataset.theme === theme
      && document.querySelector('.app-shell')?.dataset.density === density, { theme, density })
    for (const expanded of [false, true]) {
      if (expanded) {
        await page.getByRole('button', { name: '创建用户', exact: true }).click()
      }
      const layout = await page.evaluate(() => {
        const boxes = [...document.querySelectorAll('.auth-role-card, .user-create-form .field')]
          .filter(node => node.checkVisibility()).map(node => {
            const r = node.getBoundingClientRect()
            return { x: r.x, y: r.y, width: r.width, right: r.right, kind: node.className }
          })
        return { overflow: document.documentElement.scrollWidth > innerWidth + 1, width: innerWidth,
          theme: document.querySelector('.app-shell').dataset.theme, density: document.querySelector('.app-shell').dataset.density, boxes }
      })
      assert.equal(layout.overflow, false)
      assert.equal(layout.theme, theme)
      assert.equal(layout.density, density)
      assert.ok(layout.boxes.every(box => box.x >= 0 && box.right <= width + 1 && box.width >= 120))
      const cards = layout.boxes.filter(box => box.kind === 'auth-role-card')
      assert.ok(Math.abs(cards[0].y - cards[1].y) < 2 && cards[0].right < cards[1].x, 'Role summaries use two columns')
      if (expanded) {
        const fields = layout.boxes.filter(box => box.kind === 'field')
        assert.ok(fields.slice(0, 3).every(box => Math.abs(box.y - fields[0].y) < 2), 'New-user short fields share a row')
        assert.equal(fields.length, 3)
      }
      result.layouts.push({ width, theme, density, expanded, ...layout })
      if (theme === 'light' && width === 1440 || theme === 'dark' && width === 1060) {
        await page.screenshot({ path: path.join(output, `users-${width}-${theme}-${expanded ? 'expanded' : 'default'}.png`), fullPage: true })
      }
      if (expanded) {
        await page.getByRole('button', { name: '收起创建用户', exact: true }).click()
      }
    }
  }
  result.checks.push('Eight layouts: per-user light/dark themes, fixed comfortable density, 1060/1440 widths, forms closed/open')
  await page.getByRole('button', { name: '创建用户', exact: true }).click()
  const choices = page.getByLabel('新用户角色')
  assert.equal(await choices.inputValue(), String(analyst.id))
  assert.deepEqual(await choices.locator('option').allTextContents(), ['分析员', '方法管理员', '只读用户', '系统管理员'])
  assert.deepEqual(await choices.evaluate(select => [...select.options].map(option => Number(option.value))),
    rolesBefore.filter(item => item.built_in).map(item => item.id))
  await choices.selectOption(String(role.id))
  const refresh = page.locator('.auth-page').getByRole('button', { name: '刷新', exact: true })
  const submit = page.locator('.user-create-form button[type="submit"]')
  await page.route('**/api/v1/roles', route => route.fulfill({ json: [] }), { times: 1 })
  await refresh.click()
  await choices.locator('option').first().waitFor({ state: 'detached' })
  await refresh.waitFor()
  assert.equal(await choices.isDisabled(), true)
  assert.equal(await submit.isDisabled(), true)
  const refreshed = page.waitForResponse(r => r.url().endsWith('/api/v1/roles'))
  await refresh.click()
  await refreshed
  await choices.locator('option').first().waitFor({ state: 'attached' })
  await refresh.waitFor()
  assert.equal(await submit.isEnabled(), true)
  assert.equal(await choices.inputValue(), String(role.id))
  await page.getByLabel('用户名', {exact:true}).fill('legacy_qa')
  await page.getByLabel('初始密码', {exact:true}).fill(password)
  const duplicate = page.waitForResponse(r => r.url().endsWith('/api/v1/users') && r.request().method() === 'POST')
  await page.locator('.user-create-form button[type="submit"]').click()
  assert.equal((await duplicate).status(), 409)
  assert.equal(await choices.inputValue(), String(role.id))
  result.checks.push('New accounts require one of four built-in roles. Refresh and duplicate-name errors retain the selection')
  await page.getByLabel('用户名', { exact: true }).fill('permission_qa')
  await page.getByLabel('初始密码', { exact: true }).fill('QaTest-2026!')
  await page.getByLabel('新用户角色').selectOption(String(role.id))
  await page.getByRole('button', { name: '收起创建用户', exact: true }).click()
  await page.getByRole('button', { name: '创建用户', exact: true }).click()
  assert.equal(await page.getByLabel('用户名', { exact: true }).inputValue(), 'permission_qa')
  assert.equal(await page.getByLabel('新用户角色').inputValue(), String(role.id))
  const created = page.waitForResponse(response => response.url().endsWith('/api/v1/users') && response.request().method() === 'POST')
  await page.locator('.user-create-form').getByRole('button', { name: '创建用户', exact: true }).click()
  assert.equal((await created).status(), 201)
  const user = (await call(page, '/api/v1/users')).find(item => item.username === 'permission_qa')
  assert.deepEqual(user.role_ids, [role.id])
  const audit = await call(page, '/api/v1/audit')
  assert.deepEqual(roleWrites, [])
  assert.deepEqual(await call(page, '/api/v1/roles'), rolesBefore)
  assert.deepEqual((await call(page, '/api/v1/users')).find(u => u.username === 'legacy_qa').role_ids, [legacy.id])
  assert.ok(audit.some(item => item.action === 'user.create' && item.target_id === user.id))
  const auth = await call(page, '/api/v1/auth/login', { username: 'permission_qa', password: 'QaTest-2026!' })
  assert.deepEqual(sorted(auth.user.permissions), sorted(role.permission_keys))
  const prior = await call(page, '/api/v1/auth/login', { username: 'legacy_qa', password })
  assert.deepEqual(sorted(prior.user.permissions), sorted(legacy.permission_keys))
  await page.evaluate(token => sessionStorage.setItem('geospectrum.token', token), prior.access_token)
  await page.reload()
  await page.getByTestId('workspace').waitFor()
  await go()
  await page.waitForFunction(count => document.querySelectorAll('.auth-role-card').length === count, displayedCount)
  assert.equal(await page.getByRole('button', { name: '创建用户', exact: true }).count(), 0)
  assert.equal(await page.getByRole('button', { name: '自定义角色', exact: true }).count(), 0)
  assert.equal(await page.locator('.role-create-form, .user-create-form').count(), 0)
  const forbidden = await page.evaluate(async () => {
    const config = window.__TAURI__?.core ? await window.__TAURI__.core.invoke('runtime_config') : null
    const headers = { 'Content-Type': 'application/json', Authorization: `Bearer ${sessionStorage.getItem('geospectrum.token')}`,
      ...(config ? { 'X-GeoSpectrum-Process-Key': config.process_key } : {}) }
    const response = await fetch(`${config?.api_base || ''}/api/v1/users`, { method: 'POST', headers,
      body: JSON.stringify({ username: 'forbidden', password: 'QaTest-2026!', role_ids: [] }) })
    return response.status
  })
  assert.equal(forbidden, 403)
  result.checks.push('User receives the selected role, audit exists, read-only UI and server deny unauthorized account creation')
}
