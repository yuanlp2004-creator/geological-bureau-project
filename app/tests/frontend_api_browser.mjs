/** R4 browser integration: isolated API server, real downloads, and a controlled Tauri bridge. */
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { spawn, spawnSync } from 'node:child_process'
import { createServer } from 'node:net'
import { mkdtemp, mkdir, readFile, rm, writeFile } from 'node:fs/promises'
import { createWriteStream } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const { chromium } = require(process.env.PLAYWRIGHT_MODULE_PATH || 'playwright')
const app = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const output = process.env.API_BROWSER_OUTPUT || path.join(app, '.local/test-runs/api-browser')
await mkdir(output, { recursive: true })
const data = await mkdtemp(path.join(tmpdir(), 'geospectrum-r4-'))
const children = [],
  logs = [],
  checks = []
let browser, activePage
let closingServers = false

async function freePort() {
  const server = createServer()
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
  const port = server.address().port
  await new Promise((resolve) => server.close(resolve))
  return port
}

function start(command, args, cwd, env, name) {
  const log = createWriteStream(path.join(output, `${name}.log`))
  logs.push(log)
  const child = spawn(command, args, {
    cwd,
    env: { ...process.env, ...env },
    windowsHide: true,
    stdio: ['ignore', 'pipe', 'pipe']
  })
  child.stdout.pipe(log, { end: false })
  child.stderr.pipe(log, { end: false })
  child.on('error', (error) => {
    child.launchError = error
  })
  child.once('exit', (code, signal) => {
    if (closingServers) return
    const reason = signal || (code === null ? 'unknown' : `${code} (0x${(code >>> 0).toString(16)})`)
    console.error(`Test server ${name} exited unexpectedly: ${reason}`)
  })
  children.push(child)
  return child
}

async function ready(url, child) {
  for (let attempt = 0; attempt < 150; attempt++) {
    if (child.launchError) throw child.launchError
    if (child.exitCode !== null) throw new Error(`Test server exited: ${url}`)
    try {
      if ((await fetch(url)).ok) return
    } catch {}
    await new Promise((resolve) => setTimeout(resolve, 100))
  }
  throw new Error(`Test server timed out: ${url}`)
}

async function logIn(page, username, password) {
  await page.getByRole('heading', { name: '登录工作台' }).waitFor()
  await page.getByLabel('用户名', { exact: true }).fill(username)
  await page.getByLabel('密码', { exact: true }).fill(password)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await page.waitForFunction(() => !!sessionStorage.getItem('geospectrum.token') && !document.querySelector('.auth-form'))
}

try {
  let analysisFixture
  const testAnalysisOptions = process.argv.includes('--analysis-options')
  const testWorkbenches = process.argv.includes('--workbench-toolbars')
  const seededOperator = testAnalysisOptions || testWorkbenches
  const adminName = seededOperator ? 'spec-gap-operator' : 'r4-admin'
  const adminPassword = seededOperator ? 'correct-horse' : 'r4-test-password'
  if (process.argv.includes('--analysis-notices')) {
    const seeded = spawnSync(process.env.GEOSPECTRUM_PYTHON || 'python',
      ['-m', 'tests.test_analysis_spectral_quality', data], { cwd: app, windowsHide: true, encoding: 'utf8' })
    assert.equal(seeded.status, 0, seeded.stderr)
  }
  if (process.argv.includes('--sample-feedback')) {
    const seeded = spawnSync(process.env.GEOSPECTRUM_PYTHON || 'python',
      ['-m', 'tests.test_completed_sample_concentrations', data], { cwd: app, windowsHide: true, encoding: 'utf8' })
    assert.equal(seeded.status, 0, seeded.stderr)
  }
  if (process.argv.includes('--work-files') || process.argv.includes('--spectral-work-files')) {
    const fixture = process.argv.includes('--work-files') ? 'tests.test_work_files' : 'tests.test_spectral_work_files'
    const seeded = spawnSync(process.env.GEOSPECTRUM_PYTHON || 'python',
      ['-m', fixture, data], { cwd: app, windowsHide: true, encoding: 'utf8' })
    assert.equal(seeded.status, 0, seeded.stderr)
  }
  if (process.argv.includes('--analysis-units')) {
    assert.ok(!seededOperator, 'Run the two analysis fixtures in separate browser runs')
    const seeded = spawnSync(process.env.GEOSPECTRUM_PYTHON || 'python', [path.join(app, 'tests/seed_analysis_units.py'), data],
      { cwd: app, windowsHide: true, encoding: 'utf8' })
    assert.equal(seeded.status, 0, seeded.stderr)
  }
  if (seededOperator) {
    const seeded = spawnSync(process.env.GEOSPECTRUM_PYTHON || 'python', [path.join(app, 'tests/seed_analysis_options.py'), data],
      { cwd: app, windowsHide: true, encoding: 'utf8' })
    assert.equal(seeded.status, 0, seeded.stderr)
    analysisFixture = JSON.parse(await readFile(path.join(data, 'operator-fixture.json'), 'utf8'))
  }
  const backendPort = await freePort(),
    frontendPort = await freePort()
  const backendUrl = `http://127.0.0.1:${backendPort}`,
    url = `http://127.0.0.1:${frontendPort}`
  const backend = start(
    process.env.GEOSPECTRUM_PYTHON || 'python',
    ['-m', 'uvicorn', 'backend.main:app', '--host', '127.0.0.1', '--port', String(backendPort)],
    app,
    { SPECTRUM_DATA_DIR: data },
    'backend'
  )
  await ready(`${backendUrl}/health`, backend)
  const vite = start(
    process.execPath,
    [
      path.join(app, 'frontend/node_modules/vite/bin/vite.js'),
      '--configLoader',
      'runner',
      '--host',
      '127.0.0.1',
      '--port',
      String(frontendPort),
      '--strictPort'
    ],
    path.join(app, 'frontend'),
    // The runner owns the server lifetime. EOF on ignored stdin must not stop Vite mid-test.
    { VITE_API_TARGET: backendUrl, CI: 'true' },
    'vite'
  )
  await ready(url, vite)
  browser = await chromium.launch({ headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge' })
  const traceFailures = context => {
    if (!process.env.API_BROWSER_TRACE) return
    context.on('requestfailed', request => {
      const reason = request.failure()?.errorText
      if (reason !== 'net::ERR_ABORTED') console.warn('Request failed', request.method(), new URL(request.url()).pathname, reason)
    })
  }
  const context = await browser.newContext({ acceptDownloads: true })
  traceFailures(context)
  const page = await context.newPage()
  activePage = page
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 90_000 })
  if (!seededOperator) {
    await page.getByRole('heading', { name: '初始化本地管理员' }).waitFor()
    await page.getByLabel('用户名', { exact: true }).fill(adminName)
    await page.getByLabel('密码', { exact: true }).fill(adminPassword)
    await page.getByLabel('确认密码', { exact: true }).fill(adminPassword)
    await page.getByRole('button', { name: '创建管理员' }).click()
  }
  await page.getByRole('heading', { name: '登录工作台' }).waitFor()
  await page.getByLabel('用户名', { exact: true }).fill(adminName)
  await page.getByLabel('密码', { exact: true }).fill('wrong-password')
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await page.getByText('用户名或密码错误', { exact: true }).waitFor()
  await logIn(page, adminName, adminPassword)
  checks.push(seededOperator ? 'invalid password and successful login using the seeded operator' : 'real UI bootstrap, invalid password and successful login')
  if (process.argv.includes('--sample-management')) {
    const { checkSampleManagement } = await import('./sample_management_workflow.mjs')
    await checkSampleManagement(page, analysisFixture, checks, output)
  }
  if (process.argv.includes('--sample-feedback')) {
    const { checkSampleFeedback } = await import('./sample_feedback_workflow.mjs')
    await checkSampleFeedback(page, checks, output)
  }
  if (process.argv.includes('--work-files')) {
    const { checkWorkFiles } = await import('./work_files_workflow.mjs')
    await checkWorkFiles(page, checks, data, output)
    const { checkMethodWorkFiles } = await import('./method_work_files_workflow.mjs')
    await checkMethodWorkFiles(page, checks, data, output)
  }
  if (process.argv.includes('--spectral-work-files')) {
    const { checkSpectralWorkFiles } = await import('./work_files_workflow.mjs')
    await checkSpectralWorkFiles(page, checks)
  }
  if (testWorkbenches) {
    const { checkWorkbenchToolbars } = await import('./workbench_toolbar_parity.mjs')
    await checkWorkbenchToolbars(page, analysisFixture, data, output)
    checks.push('seven workbenches match the ordered controls for their file type and mode')
  }
  if (testAnalysisOptions) {
    await page.getByTestId('workspace').waitFor()
    const { checkAnalysisOptions } = await import('./analysis_options_workflow.mjs')
    await checkAnalysisOptions(page, checks, analysisFixture, output)
    const { checkAnalysisQualityDialog } = await import('./analysis_quality_dialog_workflow.mjs')
    await checkAnalysisQualityDialog(page, checks, analysisFixture)
  }

  const history = await page.evaluate(async () => {
    const headers = { Authorization: `Bearer ${sessionStorage.getItem('geospectrum.token')}` }
    const paths = ['/api/v1/hardware-acquisitions/tasks', '/api/v1/mercury-calibrations/sessions']
    return Promise.all(paths.map(async (path) => {
      const read = await fetch(path, { headers })
      const write = await fetch(path, { method: 'POST', headers })
      return { status: read.status, rows: await read.json(), retired: write.status }
    }))
  })
  assert.deepEqual(history, Array(2).fill({ status: 200, rows: [], retired: 405 }))
  checks.push('legacy task and session collections remain readable; creation is retired')

  const business = await page.evaluate(async () => {
    const boundary = await import('/src/api/index.ts')
    const token = sessionStorage.getItem('geospectrum.token')
    const created = await boundary.api.createMethod(token, { name: 'R4-browser-method' })
    const methods = await boundary.api.methods(token)
    const settings = await boundary.api.methodPrintSettings(token)
    const pdf = await boundary.api.methodPdf(token, created.id, null, settings)
    window.__r4Pdf = pdf.blob
    let badSettings
    try {
      await boundary.api.saveSettings(token, { display: { density: 'invalid' } })
    } catch (e) {
      badSettings = { typed: e instanceof boundary.ApiError, status: e.status, code: e.code }
    }
    let noPicker
    try {
      await boundary.selectLegacyDirectory()
    } catch (e) {
      noPicker = e.message
    }
    return {
      listed: methods.some((m) => m.id === created.id),
      pdfSize: pdf.blob.size,
      pageCount: pdf.pageCount,
      pdfHeader: await pdf.blob.slice(0, 5).text(),
      badSettings,
      noPicker,
      ws: await boundary.eventSocketUrl(token)
    }
  })
  assert.equal(business.listed, true)
  assert.ok(business.pdfSize > 100 && business.pageCount > 0)
  assert.equal(business.pdfHeader, '%PDF-')
  assert.deepEqual(business.badSettings, { typed: true, status: 422, code: 'request_validation_failed' })
  assert.match(business.noPicker, /浏览器模式/)
  assert.ok(business.ws.startsWith(`ws://127.0.0.1:${frontendPort}/ws/events?access_token=`))
  checks.push('real method create/list/PDF response; structured 422; browser directory fallback; WebSocket URL')

  for (const kind of ['pdf', 'csv']) {
    const downloadPromise = page.waitForEvent('download')
    await page.evaluate(async (kind) => {
      const { saveFile } = await import('/src/api/index.ts')
      const blob = kind === 'pdf' ? window.__r4Pdf : new Blob(['样品,数值\nA,1\n'], { type: 'text/csv' })
      await saveFile(blob, `r4.${kind}`)
    }, kind)
    const download = await downloadPromise
    assert.equal(download.suggestedFilename(), `r4.${kind}`)
    const bytes = await readFile(await download.path())
    if (kind === 'pdf') assert.equal(bytes.subarray(0, 5).toString(), '%PDF-')
    else assert.equal(bytes.toString('utf8'), '样品,数值\nA,1\n')
  }
  checks.push('real browser PDF and UTF-8 CSV downloads with byte verification')
  if (process.argv.includes('--output-history')) {
    const { checkOutputHistory } = await import('./output_history_workflow.mjs')
    await checkOutputHistory(page, checks, data, output)
  }
  if (process.argv.includes('--form-feedback')) {
    const { checkFormFeedback } = await import('./form_feedback_workflow.mjs')
    await checkFormFeedback(page, checks)
  }
  if (process.argv.includes('--legacy-exposure')) {
    const { checkLegacyExposure } = await import('./legacy_exposure_workflow.mjs')
    await checkLegacyExposure(page, checks, output)
  }
  if (process.argv.includes('--dispersion-line-search')) {
    const { checkDispersionLineSearch } = await import('./legacy_dispersion_workflow.mjs')
    await checkDispersionLineSearch(page, checks)
  }
  if (process.argv.includes('--spectrum-file-workflows')) {
    const { checkSpectrumFileWorkflows } = await import('./spectrum_file_workflow.mjs')
    await checkSpectrumFileWorkflows(page, data, checks, logIn)
  }
  if (process.argv.includes('--legacy-viewing')) {
    const { call } = await import('./contract_browser_support.mjs')
    const { prepareContinuousCaptureMethod } = await import('./continuous_capture_workflow.mjs')
    const { checkLegacyViewing } = await import('./legacy_viewing_workflow.mjs')
    await prepareContinuousCaptureMethod(page)
    const base = '/api/v1/acquisitions/tasks'
    const draft = await call(page, base, { name: '查看权限验证', task_kind: 'evaporation', burn_frame_count: 4 })
    assert.equal(draft.profile.transport, 'simulator')
    let task = await call(page, `${base}/${draft.id}/start`, {})
    for (let i = 0; i < 12 && task.status !== 'completed'; i++) task = await call(page, `${base}/${draft.id}/step`, {})
    assert.equal(task.status, 'completed')
    const result = { checks, layouts: [] }
    await checkLegacyViewing(page, result, output, undefined, data)
    await writeFile(path.join(output, 'legacy-viewing.json'), JSON.stringify(result, null, 2))
    await page.getByRole('button', { name: '退出登录', exact: true }).click()
    await logIn(page, adminName, adminPassword)
  }
  if (process.argv.includes('--disclosure-cleanup')) {
    const { checkDisclosureCleanup } = await import('./disclosure_cleanup_workflow.mjs')
    await checkDisclosureCleanup(page, data, output, checks, logIn)
  }
  if (process.argv.includes('--analysis-units')) {
    const { checkAnalysisUnits } = await import('./analysis_units_workflow.mjs')
    await checkAnalysisUnits(page, checks, output)
  }
  if (process.argv.includes('--analysis-notices')) {
    const { checkAnalysisNotices } = await import('./analysis_notices_workflow.mjs')
    await checkAnalysisNotices(page, checks, output)
  }
  if (process.argv.includes('--method-confirmation')) {
    const { checkMethodConfirmation } = await import('./method_confirmation_workflow.mjs')
    await checkMethodConfirmation(page, checks)
  }
  if (process.argv.includes('--method-save')) {
    const { checkMethodSave } = await import('./method_save_workflow.mjs')
    await checkMethodSave(page, analysisFixture, { checks, layouts: [] }, output)
  }
  if (process.argv.includes('--spectral-layout')) {
    const { checkSpectralLayout } = await import('./spectral_layout_workflow.mjs')
    await checkSpectralLayout(page, checks, output)
  }
  if (process.argv.includes('--standard-points-grid')) {
    const { checkStandardPointsGrid } = await import('./standard_points_workflow.mjs')
    const { removeImportMarker } = await checkStandardPointsGrid(page, checks)
    await removeImportMarker()
    const diagnosticsUrl = /\/api\/v1\/devices\/diagnostics$/
    const activeCapture = async route => {
      const response = await route.fetch()
      const diagnostics = await response.json()
      diagnostics.ownership = { owner: 'sample-acquisition', profile_id: 1, task_id: 1, transport: 'simulator', state: 'running' }
      await route.fulfill({ response, json: diagnostics })
    }
    await page.route(diagnosticsUrl, activeCapture)
    try {
      const diagnostics = page.waitForResponse(response => diagnosticsUrl.test(response.url()))
      await page.reload()
      assert.ok((await diagnostics).ok())
      const currentDocument = await page.evaluate(() => performance.timeOrigin)
      await page.getByRole('button', { name: '刷新页面', exact: true }).click()
      await page.getByText('摄谱尚未结束，请完成或停止摄谱后再试。', { exact: true }).waitFor()
      assert.equal(await page.evaluate(() => performance.timeOrigin), currentDocument)
    } finally {
      await page.unroute(diagnosticsUrl, activeCapture)
      await page.reload()
      await page.getByTestId('workspace').waitFor()
    }
    checks.push('page reload respects an active capture reported by device diagnostics')
  }
  if (process.argv.includes('--acquisition-split')) {
    const { checkAcquisitionSplit } = await import('./acquisition_split_workflow.mjs')
    await checkAcquisitionSplit(page, checks, output)
  }
  if (process.argv.includes('--data-location')) {
    const { checkDataLocation } = await import('./device_debug_workflow.mjs')
    await checkDataLocation(page, data, output)
    checks.push('data location validation, independent save, pending path, compact layout and cancellation')
  }
  if (process.argv.includes('--device-debug')) {
    const { checkDeviceDebug } = await import('./device_debug_workflow.mjs')
    const result = { checks, layouts: [] }
    await checkDeviceDebug(page, {}, result, output)
    await writeFile(path.join(output, 'device-debug.json'), JSON.stringify(result, null, 2))
    await page.getByRole('button', { name: '退出登录', exact: true }).click()
    await logIn(page, adminName, adminPassword)
  }
  if (process.argv.includes('--ccd-parameters')) {
    const { checkCcdParameters } = await import('./device_debug_workflow.mjs')
    await checkCcdParameters(page, output)
    checks.push('CCD disabled focus and appearance in both themes, shortcut, profile save, and locked readback')
  }
  if (process.argv.includes('--serial-device')) {
    const { checkSerialProfiles } = await import('./serial_device_workflow.mjs')
    await checkSerialProfiles(page, { checks }, output)
  }
  if (process.argv.includes('--sample-entry-dialog')) {
    const { checkSampleEntryDialog } = await import('./sample_entry_dialog_workflow.mjs')
    await checkSampleEntryDialog(page, checks)
  }
  if (process.argv.includes('--queue-continuation')) {
    const { checkQueueContinuation } = await import('./queue_continuation_workflow.mjs')
    await checkQueueContinuation(page, checks, output)
  }
  if (process.argv.includes('--capture-continuation')) {
    const { checkCaptureContinuation } = await import('./capture_continuation_workflow.mjs')
    const { checkPreliminaryContinuation } = await import('./preliminary_continuation_workflow.mjs')
    const { checkSampleWorkbenchParity } = await import('./sample_workbench_parity.mjs')
    await checkCaptureContinuation(page, checks, output)
    await checkPreliminaryContinuation(page, checks)
    await checkSampleWorkbenchParity(page, checks, output)
  }
  if (process.argv.includes('--settings-cleanup')) {
    const { checkSettingsCleanup } = await import('./settings_cleanup_workflow.mjs')
    await checkSettingsCleanup(page, { checks, layouts: [] }, output)
  }
  if (process.argv.includes('--turn-replay')) {
    const { checkTurnReplay } = await import('./turn_replay_workflow.mjs')
    await checkTurnReplay(page, checks, output)
  }
  if (process.argv.includes('--continuous-capture') || process.argv.includes('--mercury-positioning')) {
    const { checkPreliminaryContinuousCapture } = await import('./continuous_capture_workflow.mjs')
    await checkPreliminaryContinuousCapture(page, checks)
  }
  if (process.argv.some(flag => ['--alignment-turn', '--alignment-positioning', '--mercury-positioning'].includes(flag))) {
    const { checkAlignmentTurns } = await import('./alignment_turn_workflow.mjs')
    await checkAlignmentTurns(page, checks, output)
  }
  if (process.argv.includes('--pages') || process.argv.includes('--navigation')) {
    const { checkPages } = await import('./frontend_pages_checks.mjs')
    await checkPages(page, checks)
  }
  if (process.argv.includes('--pages') || process.argv.includes('--request-races')) {
    const { checkRequestRaces } = await import('./frontend_request_races.mjs')
    await checkRequestRaces(page, checks)
  }
  if (process.argv.includes('--pages') || process.argv.includes('--postprocessing')) {
    const { checkPostprocessing } = await import('./frontend_postprocessing_checks.mjs')
    await checkPostprocessing(page, checks)
  }
  if (process.argv.includes('--pages') || process.argv.includes('--fixes')) {
    const { checkFixes } = await import('./frontend_fix_checks.mjs')
    await checkFixes(page, checks)
  }

  await page.route('**/api/v1/settings', (route) =>
    route.fulfill({ status: 502, contentType: 'text/plain', body: 'temporary upstream failure' })
  )
  const plainError = await page.evaluate(async () => {
    const { api, ApiError } = await import('/src/api/index.ts')
    try {
      await api.settings(sessionStorage.getItem('geospectrum.token'))
    } catch (e) {
      return { typed: e instanceof ApiError, status: e.status, message: e.message }
    }
  })
  assert.deepEqual(plainError, { typed: true, status: 502, message: 'temporary upstream failure' })
  await page.unroute('**/api/v1/settings')
  const browserFailure = await page.evaluate(async () => {
    const { api } = await import('/src/api/index.ts')
    const nativeFetch = window.fetch
    let attempts = 0
    window.fetch = async () => {
      attempts++
      throw new TypeError('browser connection failure')
    }
    try {
      await api.health()
    } catch (e) {
      return { attempts, message: e.message }
    } finally {
      window.fetch = nativeFetch
    }
  })
  assert.deepEqual(browserFailure, { attempts: 1, message: 'browser connection failure' })
  const logout = await page.evaluate(async () => {
    const { api, ApiError } = await import('/src/api/index.ts')
    const token = sessionStorage.getItem('geospectrum.token')
    const empty = await api.logout(token)
    try {
      await api.me(token)
    } catch (e) {
      return { empty: empty === undefined, status: e.status, typed: e instanceof ApiError }
    }
  })
  assert.deepEqual(logout, { empty: true, status: 401, typed: true })
  await page.reload()
  await page.getByRole('heading', { name: '登录工作台' }).waitFor()
  assert.equal(await page.evaluate(() => sessionStorage.getItem('geospectrum.token')), null)
  checks.push('plain HTTP error, no browser retry, 204 logout, 401 rejection and UI session recovery')
  assert.deepEqual(errors, [])

  const startupPage = await context.newPage()
  activePage = startupPage
  let accountChecks = 0
  const accountStatus = '**/api/v1/auth/status'
  await startupPage.route(accountStatus, (route) => {
    if (++accountChecks <= 3) return route.fulfill({ status: 503, json: { detail: 'test unavailable' } })
    return route.continue()
  })
  await startupPage.goto(url)
  await startupPage.getByText('正在启动软件…', { exact: true }).waitFor()
  await startupPage.getByText('本机服务启动失败', { exact: true }).waitFor()
  assert.equal(accountChecks, 3)
  assert.equal(await startupPage.getByRole('heading', { name: '登录工作台' }).count(), 0)
  await startupPage.getByRole('button', { name: '重试', exact: true }).click()
  await startupPage.getByRole('heading', { name: '登录工作台' }).waitFor()
  assert.equal(accountChecks, 4)

  let healthChecks = 0
  let manifestReads = 0
  let allowManifest = false
  const capabilityRoute = '**/api/v1/capabilities'
  await startupPage.route('**/health', (route) => ++healthChecks === 1 ? route.abort('failed') : route.continue())
  await startupPage.route(capabilityRoute, (route) => {
    manifestReads++
    return allowManifest ? route.continue() : route.fulfill({ status: 503, json: { detail: 'test unavailable' } })
  })
  await logIn(startupPage, adminName, adminPassword)
  await startupPage.getByText('正在启动软件…', { exact: true }).waitFor()
  assert.equal(await startupPage.getByTestId('app-shell').count(), 0)
  await startupPage.getByText('工作台加载失败', { exact: true }).waitFor()
  assert.equal(healthChecks, 2)
  assert.equal(manifestReads, 3)
  allowManifest = true
  await startupPage.getByRole('button', { name: '重试', exact: true }).click()
  await startupPage.getByTestId('workspace').waitFor()
  assert.equal(manifestReads, 4)
  assert.equal(await startupPage.getByText('等待连接', { exact: true }).count(), 0)

  await startupPage.unroute(capabilityRoute)
  let transientReads = 0
  await startupPage.route(capabilityRoute, (route) => ++transientReads === 1
    ? route.fulfill({ status: 503, json: { detail: 'test unavailable' } })
    : route.continue())
  await startupPage.reload()
  await startupPage.getByTestId('workspace').waitFor()
  assert.equal(transientReads, 2)
  assert.equal(await startupPage.getByRole('button', { name: '重试', exact: true }).count(), 0)
  checks.push('account and workspace wait through bounded retries, then recover from transient or persistent read failures')
  await startupPage.close()

  // Controlled bridge tests exercise client/native command mapping, not an actual OS dialog.
  const desktop = await browser.newContext()
  traceFailures(desktop)
  await desktop.addInitScript(() => {
    window.__r4NativeCalls = []
    const recovered = sessionStorage.getItem('r4.recovered-generation')
    window.__r4Runtime = { api_base: location.origin, process_key: recovered ?? 'r4-desktop-key',
      generation: recovered ?? 'first', status: 'running', recovered: recovered !== null }
    window.__TAURI__ = {
      core: {
        invoke: async (command, args) => {
          window.__r4NativeCalls.push({ command, args })
          if (command === 'runtime_config') return window.__r4Runtime
          if (window.__r4NativeError) throw new Error('native operation failed')
          return window.__r4NativeResult ?? null
        }
      },
      event: {
        listen: async (_event, listener) => {
          window.__r4Lifecycle = listener
          return () => { window.__r4Lifecycle = undefined }
        }
      }
    }
  })
  const nativePage = await desktop.newPage()
  await nativePage.goto(url)
  await nativePage.getByRole('heading', { name: '登录工作台' }).waitFor()
  const result = await nativePage.evaluate(async () => {
    const boundary = await import('/src/api/index.ts')
    const { ensureBackendReady, resetBackendReady } = await import('/src/api/client.ts')
    const nativeFetch = window.fetch
    let retries = 0,
      header
    window.fetch = async (input, init) => {
      header = init.headers['X-GeoSpectrum-Process-Key']
      if (++retries < 3) throw new TypeError('test transient connection failure')
      return nativeFetch(input, init)
    }
    try {
      resetBackendReady()
      await Promise.all([ensureBackendReady(), ensureBackendReady()])
    } finally {
      window.fetch = nativeFetch
    }
    const ws = await boundary.eventSocketUrl('sample token')
    const { selectDataDirectory, openSampleDirectory } = await import('/src/platform/files.ts')
    await openSampleDirectory()
    const cancelledDataPath = await selectDataDirectory()
    const cancelDirectory = await boundary.selectLegacyDirectory()
    const cancelSave = await boundary.savePdfFile(new Blob(['%PDF-test']), 'test.pdf')
    await boundary.savePdfFile(new Blob(['%PDF-test']), 'Cu"10-v4-方法参数.pdf')
    await boundary.saveFile(new Blob(['data']), 'NUL.txt')
    await boundary.saveFile(new Blob(['data']), '过期.txt', () => false)
    window.__r4NativeResult = 'C:\\selected'
    const selected = await boundary.selectLegacyDirectory()
    const dataPath = await selectDataDirectory()
    window.__r4NativeError = true
    let failure
    try {
      await boundary.selectLegacyDirectory()
    } catch (e) {
      failure = e.message
    }
    return { header, retries, ws, cancelDirectory, cancelSave, selected, cancelledDataPath, dataPath, failure, calls: window.__r4NativeCalls }
  })
  assert.equal(result.header, 'r4-desktop-key')
  assert.equal(result.retries, 3)
  assert.equal(new URL(result.ws).searchParams.get('process_key'), 'r4-desktop-key')
  assert.equal(new URL(result.ws).searchParams.get('access_token'), 'sample token')
  assert.equal(result.cancelDirectory, null)
  assert.equal(result.cancelledDataPath, null)
  assert.equal(result.dataPath, 'C:\\selected')
  assert.equal(result.calls.filter(c => c.command === 'select_data_directory').length, 2)
  const openFolder = result.calls.filter(c => c.command === 'open_sample_directory')
  assert.equal(openFolder.length, 1)
  assert.equal(openFolder[0].args, undefined)
  assert.equal(result.cancelSave, null)
  assert.equal(result.selected, 'C:\\selected')
  assert.equal(result.failure, 'native operation failed')
  assert.equal(result.calls.filter((c) => c.command === 'runtime_config').length, 1)
  const saved = result.calls.find((c) => c.command === 'save_export_file')
  assert.deepEqual(saved.args, {
    fileName: 'test.pdf',
    contentType: 'application/pdf',
    bytes: [...Buffer.from('%PDF-test')]
  })
  assert.deepEqual(result.calls.filter(c => c.command === 'save_export_file').map(c => c.args.fileName),
    ['test.pdf', 'Cu_10-v4-方法参数.pdf', '_NUL.txt'])
  checks.push('controlled Tauri bridge: shared handshake, key, retry, file bytes, picker/save cancellation and failure')
  activePage = nativePage
  await logIn(nativePage, adminName, adminPassword)
  const draft = nativePage.getByLabel('新方法名称')
  const newMethod = nativePage.getByRole('navigation', { name: '常用快捷方式' }).getByRole('button', { name: '新建方法' })
  await newMethod.click()
  await draft.fill('恢复测试草稿')
  await draft.evaluate((input) => { input.dataset.beforeRecovery = 'draft' })
  const retireToken = () => nativePage.evaluate(async () => {
    const token = sessionStorage.getItem('geospectrum.token')
    const revoked = await fetch('/api/v1/auth/logout', { method: 'POST', headers: { Authorization: `Bearer ${token}` } })
    if (!revoked.ok) throw new Error(`Could not expire the old session: ${revoked.status}`)
    return token
  })
  const swapBackend = (generation, status) => nativePage.evaluate(({ generation, status }) => {
    window.__r4Runtime = { api_base: location.origin, process_key: generation, generation, status, recovered: true }
    window.__r4Lifecycle({ payload: { generation, status, recovered: true } })
  }, { generation, status })
  const replaceIdleBackend = async (generation, beforeReady = async () => {}) => {
    const oldToken = await retireToken()
    await swapBackend(generation, 'recovering')
    await nativePage.getByText('正在恢复软件…', { exact: true }).waitFor()
    assert.equal(await draft.evaluate((input) => input.closest('[inert]') !== null), true)
    await beforeReady()
    await swapBackend(generation, 'running')
    await nativePage.getByText('本地服务已恢复，请重新登录。', { exact: true }).waitFor()
    assert.equal(await draft.isVisible(), false)
    assert.equal(await nativePage.evaluate(() => sessionStorage.getItem('geospectrum.token')), null)
    return oldToken
  }
  const retiredToken = await replaceIdleBackend('replacement')
  await logIn(nativePage, adminName, adminPassword)
  await nativePage.getByText('本地服务已恢复', { exact: true }).waitFor()
  assert.notEqual(await nativePage.evaluate(() => sessionStorage.getItem('geospectrum.token')), retiredToken)
  assert.equal(await draft.inputValue(), '恢复测试草稿')
  assert.equal(await draft.getAttribute('data-before-recovery'), 'draft')
  assert.equal(await draft.evaluate((input) => input.closest('[inert]') !== null), false)
  checks.push('desktop idle recovery reattaches the existing method editor with unsaved input')

  const { call } = await import('./contract_browser_support.mjs')
  await logIn(page, adminName, adminPassword)
  const previousMethod = await call(page, '/api/v1/methods/current')
  const replacementMethod = await call(page, '/api/v1/methods', { name: 'R4-recovery-switch', conditions: {
    exposure_mode: 'line_interval', frame_count: 2,
    angle_exposures: [{ angle_deg: 0, storage_mode: 'averaged', start_frame: 1, end_frame: 2 }]
  } })
  const line = JSON.parse(await readFile(new URL('./fixtures/station17-line.json', import.meta.url), 'utf8'))
  await call(page, `/api/v1/methods/${replacementMethod.id}/lines`, line)
  await call(page, `/api/v1/methods/${replacementMethod.id}/publish`, {})
  await draft.fill('旧方法私有草稿')
  await replaceIdleBackend('changed-method', async () => {
    const selected = await call(page, '/api/v1/methods/current', { method_id: replacementMethod.id })
    assert.equal(selected.method_id, replacementMethod.id)
    assert.notEqual(selected.method_id, previousMethod.method_id)
  })
  await logIn(nativePage, adminName, adminPassword)
  await nativePage.getByTestId('workspace').waitFor()
  await nativePage.locator('.workspace-method').getByText(replacementMethod.name, { exact: true }).waitFor()
  assert.equal(await nativePage.getByTestId('methods-page').count(), 0)
  assert.equal(await draft.count(), 0)
  await newMethod.click()
  await draft.waitFor()
  assert.equal(await draft.inputValue(), '')
  checks.push('desktop idle recovery discards the old page and draft when the current method changes before the same user logs in')

  const secondAccount = { username: 'r4-other-admin', password: 'r4-other-password' }
  const roles = await call(page, '/api/v1/roles')
  const adminRole = roles.find(role => role.name === 'system_administrator')
  assert.ok(adminRole)
  const secondUser = await call(page, '/api/v1/users', { ...secondAccount, role_ids: [adminRole.id] })
  const originalUser = await call(nativePage, '/api/v1/auth/me')
  assert.notEqual(secondUser.id, originalUser.id)
  await draft.fill('原账号私有草稿')
  await replaceIdleBackend('different-user')
  await logIn(nativePage, secondAccount.username, secondAccount.password)
  await nativePage.getByTestId('workspace').waitFor()
  const restoredUser = await call(nativePage, '/api/v1/auth/me')
  assert.equal(restoredUser.id, secondUser.id)
  assert.deepEqual([...restoredUser.permissions].sort(), [...originalUser.permissions].sort())
  assert.equal((await call(nativePage, '/api/v1/methods/current')).method_id, replacementMethod.id)
  assert.equal(await nativePage.getByTestId('methods-page').count(), 0)
  assert.equal(await draft.count(), 0)
  await newMethod.click()
  await draft.waitFor()
  assert.equal(await draft.inputValue(), '')
  checks.push('desktop idle recovery opens a clean workspace for a different account with identical permissions and current method')

  const signedInToken = await nativePage.evaluate(() => {
    sessionStorage.setItem('r4.recovered-generation', 'different-user')
    return sessionStorage.getItem('geospectrum.token')
  })
  const afterRefresh = nativePage.waitForEvent('domcontentloaded')
  await nativePage.getByRole('button', { name: '刷新页面', exact: true }).click()
  await afterRefresh
  await nativePage.getByTestId('methods-page').waitFor()
  assert.equal(await nativePage.evaluate(() => sessionStorage.getItem('geospectrum.token')), signedInToken)
  assert.equal(await draft.count(), 0)
  checks.push('a document reload retains the signed-in session after an earlier sidecar recovery')

  await writeFile(
    path.join(output, 'result.json'),
    JSON.stringify({ status: 'passed', checks, nativeDialogTested: false }, null, 2)
  )
  console.log(JSON.stringify({ status: 'passed', checks, nativeDialogTested: false }, null, 2))
} catch (error) {
  if (activePage) {
    await writeFile(path.join(output, 'failure.html'), await activePage.content()).catch(() => {})
    await activePage.screenshot({ path: path.join(output, 'failure.png') }).catch(() => {})
  }
  throw error
} finally {
  closingServers = true
  if (browser) await browser.close().catch(() => {})
  for (const child of children.reverse()) {
    if (child.exitCode !== null || !child.pid) continue
    if (process.platform === 'win32')
      spawnSync('taskkill', ['/PID', String(child.pid), '/T', '/F'], { windowsHide: true, stdio: 'ignore' })
    child.kill('SIGTERM')
  }
  logs.forEach((log) => log.end())
  assert.equal(path.dirname(path.resolve(data)), path.resolve(tmpdir()))
  assert.ok(path.basename(data).startsWith('geospectrum-r4-'))
  await rm(data, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 })
}
