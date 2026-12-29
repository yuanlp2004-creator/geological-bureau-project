import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { call } from './contract_browser_support.mjs'

/** R5 checks share the isolated servers and authenticated browser from test:api. */
export async function checkPages(page, checks) {
  const { entries, manifestTargets, boundTargets, unknownPageVisible } = await page.evaluate(async () => {
    const { api } = await import('/src/api/index.ts')
    const { navigationEntries } = await import('/src/navigation.ts')
    const { workspacePages } = await import('/src/layout/workspacePages.tsx')
    const token = sessionStorage.getItem('geospectrum.token')
    const { capabilities } = await api.capabilities()
    const permissions = (await api.me(token)).permissions
    const manifestEntries = capabilities.flatMap(module => module.navigation_entries)
    const unknown = { ...manifestEntries[0], key: 'invalid.binding', page: 'unregistered-page' }
    return {
      entries: navigationEntries(capabilities, permissions),
      manifestTargets: [...new Set(manifestEntries.map(entry => entry.page))].sort(),
      boundTargets: Object.keys(workspacePages).sort(),
      unknownPageVisible: navigationEntries([{ navigation_entries: [unknown] }], permissions).length !== 0
    }
  })
  assert.deepEqual(boundTargets, [...manifestTargets, 'mercury-calibration'].sort())
  assert.equal(unknownPageVisible, false)
  async function navigate(entry) {
    assert.ok(entry, 'Expected navigation entry')
    if (entry.group === 'workspace') await page.locator('[data-navigation-group="workspace"]').click()
    else {
      const group = page.locator(`[data-navigation-group="${entry.group}"]`)
      if ((await group.getAttribute('aria-expanded')) !== 'true') await group.click()
      const button = page.getByRole('menuitem', { name: entry.label }).first()
      if ((await button.getAttribute('aria-disabled')) === 'true') return false
      const taskKind = { 'sample-acquisition': 'sample', 'evaporation-acquisition': 'evaporation' }[entry.page]
      if (taskKind || entry.page === 'dispersion') {
        // The page shell mounts before the first task read takes the switching
        // lock. Wait for actual data and the release before choosing another page.
        const [tasks] = await Promise.all([
          page.waitForResponse(response => {
            const url = new URL(response.url())
            if (entry.page === 'dispersion') return url.pathname === '/api/v1/dispersion/tasks'
            return url.pathname === '/api/v1/acquisitions/tasks' && url.searchParams.get('task_kind') === taskKind
          }),
          button.click()
        ])
        assert.equal(tasks.status(), 200, entry.key)
        if (taskKind) await page.getByTestId(`${taskKind}-acquisition-page`).waitFor()
        await page.locator(`[data-testid="spectroscopy-workbench"][data-mode="${entry.page}"][data-switch-locked="false"]`).waitFor()
      } else await button.click()
      await page.keyboard.press('Escape')
    }
    await page.locator('.breadcrumbs').getByText(entry.label, { exact: true }).waitFor()
    await page.waitForFunction(() => !!document.querySelector('.page-content'))
    return true
  }
  const methods = entries.filter((e) => e.page === 'methods')
  const lifecycle = methods.find((e) => e.key === 'methods.lifecycle')
  assert.equal(methods.length, 3)
  for (const entry of methods) {
    assert.equal(await navigate(entry), true)
    await page.locator(`[data-testid="methods-page"][data-navigation-view="${entry.view || 'lifecycle'}"]`).waitFor()
  }
  await navigate(lifecycle)
  const selector = page.getByLabel('选择编辑方法')
  await selector.locator('option:not([value=""])').first().waitFor({ state: 'attached' })
  const selectedId = Number(await selector.inputValue())
  assert.ok(selectedId > 0)
  // The validation message is rendered in the same label as the field caption.
  const numeric = page.getByTestId('methods-page').locator('label.field')
    .filter({ has: page.getByText('预激时间 (s)', { exact: true }) }).locator('input')
  const original = await call(page, `/api/v1/methods/${selectedId}`)
  const seconds = original.version.conditions.pre_excitation_seconds === 4 ? 5 : 4
  await numeric.fill(String(seconds))
  await numeric.press('Tab')
  const saved = page.waitForResponse(
    (r) => r.request().method() === 'POST' && r.url().endsWith(`/api/v1/methods/${selectedId}/save`)
  )
  await page.getByRole('button', { name: '保存', exact: true }).click()
  assert.equal((await saved).status(), 200)
  const before = await page.evaluate(async (id) => {
    const { api } = await import('/src/api/index.ts')
    return (await api.methods(sessionStorage.getItem('geospectrum.token'))).find((m) => m.id === id)
  }, selectedId)
  assert.equal(before.version.conditions.pre_excitation_seconds, seconds)
  assert.notEqual(before.version.content_sha256, original.version.content_sha256)
  assert.equal(before.description, original.description)
  let writes = 0
  const countSave = request => {
    if (request.method() === 'POST' && request.url().endsWith(`/api/v1/methods/${selectedId}/save`)) writes++
  }
  page.on('request', countSave)
  await numeric.fill('')
  await numeric.press('Enter')
  await page.getByRole('button', { name: '保存', exact: true }).click()
  assert.equal(await numeric.inputValue(), '')
  assert.equal(await numeric.evaluate((n) => n.checkValidity()), false)
  const after = await page.evaluate(async (id) => {
    const { api } = await import('/src/api/index.ts')
    return (await api.methods(sessionStorage.getItem('geospectrum.token'))).find((m) => m.id === id)
  }, selectedId)
  assert.equal(after.latest_version, before.latest_version)
  assert.equal(after.version.content_sha256, before.version.content_sha256)
  page.off('request', countSave)
  assert.equal(writes, 0)
  await numeric.fill(String(seconds))
  await numeric.press('Tab')
  await page.reload()
  await page.waitForFunction(() => !document.querySelector('.auth-form') && !!document.querySelector('.sidebar'))
  await navigate(lifecycle)
  await page.locator('[data-testid="methods-page"][data-navigation-view="conditions"]').waitFor()
  assert.equal(Number(await numeric.inputValue()), seconds)
  assert.equal(Number(await selector.inputValue()), selectedId)
  checks.push('R5: three method views, real save/reload, blank numeric rejection without a new version')

  const visited = [],
    gated = []
  for (const entry of entries.filter((candidate) => candidate.page !== 'methods')) {
    if (await navigate(entry)) {
      visited.push(entry.key)
      assert.equal(await page.locator('.error-page').count(), 0)
      await page.locator('.page-content').first().waitFor()
      if (entry.page === 'acquisition' && entry.view) {
        await page.locator(`#device-tab-${entry.view}[aria-selected="true"]`).waitFor()
      }
      if (entry.page === 'dispersion' && entry.view) {
        await page.locator(`[data-testid="spectroscopy-workbench"][data-mode="dispersion"][data-view="${entry.view}"]`).waitFor()
      }
      if (entry.page === 'postprocessing' && entry.view) {
        await page.locator(`[data-testid="postprocessing-page"][data-navigation-view="${entry.view}"]`).waitFor()
      }
    } else {
      assert.ok(entry.required_context === 'current_method' || entry.required_context === 'current_method_exp_seg', entry.key)
      gated.push(entry.key)
    }
  }
  for (const expected of ['tools.legacy-migration', 'help.about'])
    assert.ok(visited.includes(expected), expected)
  checks.push(
    `R5: page navigation mounted ${visited.join(', ')}; prerequisite gates retained for ${gated.join(', ') || 'none'}`
  )

  if (gated.length) {
    const previous = await call(page, '/api/v1/methods/current')
    const methodName = '页面装配验证方法'
    const method = await call(page, '/api/v1/methods', { name: methodName, conditions: {
      exposure_mode: 'line_interval', frame_count: 2,
      angle_exposures: [{ angle_deg: 0, storage_mode: 'full_interval', start_frame: 1, end_frame: 2 }]
    } })
    const line = JSON.parse(await readFile(new URL('./fixtures/station17-line.json', import.meta.url), 'utf8'))
    await call(page, `/api/v1/methods/${method.id}/lines`, line)
    await call(page, `/api/v1/methods/${method.id}/publish`, {})
    await call(page, `/api/v1/methods/${method.id}/open`, {})
    try {
      await page.reload()
      await page.getByTestId('workspace').waitFor()
      await page.locator('.workspace-method').getByText(methodName, { exact: true }).waitFor()
      const mounted = {
        samples: '.sample-queue-page',
        'evaporation-acquisition': '[data-testid="spectroscopy-workbench"][data-mode="evaporation-acquisition"]',
        'sample-acquisition': '[data-testid="spectroscopy-workbench"][data-mode="sample-acquisition"]',
        spectra: '[data-testid="spectrum-viewer-page"]',
        analysis: '.analysis-workbench',
        'prepared-import': '[data-testid="prepared-import-page"]'
      }
      for (const entry of entries.filter(item => gated.includes(item.key))) {
        assert.equal(await navigate(entry), true, entry.key)
        if (mounted[entry.page]) await page.locator(mounted[entry.page]).waitFor()
      }
      checks.push(`R5: published current method enables and mounts ${gated.join(', ')}`)
    } finally {
      await call(page, `/api/v1/methods/${method.id}`, undefined, 'DELETE')
      if (previous.method_id !== null) {
        await call(page, `/api/v1/methods/${previous.method_id}/open?resume_paused=true`, {})
        if (previous.status === 'paused') await call(page, `/api/v1/methods/${previous.method_id}/pause`, {})
      }
      await page.reload()
      await page.getByTestId('workspace').waitFor()
    }
  }

  const { checkSettingsCleanup } = await import('./settings_cleanup_workflow.mjs')
  await checkSettingsCleanup(page, { checks, layouts: [] })
  for (const [width, height] of [[1280, 800], [1920, 1080]]) {
    await page.setViewportSize({ width, height })
    await navigate(lifecycle)
    const layout = await page.evaluate(() => ({ width: innerWidth, scroll: document.documentElement.scrollWidth }))
    assert.ok(layout.scroll <= layout.width + 1, JSON.stringify(layout))
  }
  checks.push('R5: fixed default appearance and 1280/1920 method layouts without window overflow')

  await page.evaluate(async () => {
    const { api } = await import('/src/api/index.ts')
    const token = sessionStorage.getItem('geospectrum.token')
    const roles = await api.roles(token)
    const readOnly = roles.find((role) => role.name === 'read_only_auditor')
    await api.createUser(token, { username: 'r5-viewer', password: 'r5-viewer-pass', role_ids: [readOnly.id] })
  })
  const context = await page.context().browser().newContext()
  try {
    const viewer = await context.newPage()
    await viewer.goto(page.url())
    await viewer.evaluate(async () => {
      const { api } = await import('/src/api/index.ts')
      const result = await api.login('r5-viewer', 'r5-viewer-pass')
      sessionStorage.setItem('geospectrum.token', result.access_token)
    })
    await viewer.reload()
    await viewer.waitForFunction(
      () => !!sessionStorage.getItem('geospectrum.token') && !document.querySelector('.auth-form')
    )
    assert.equal(await viewer.locator('[data-navigation-group="methods"]').count(), 0)
    const status = await viewer.evaluate(async () => {
      const { api } = await import('/src/api/index.ts')
      try {
        await api.createMethod(sessionStorage.getItem('geospectrum.token'), { name: 'must-not-write' })
      } catch (e) {
        return e.status
      }
    })
    assert.equal(status, 403)
  } finally {
    await context.close()
  }
  checks.push('R5: real read-only login, hidden method navigation and server-side write denial')
}
