import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import path from 'node:path'
import { calibrateOperatorDesk, call } from './contract_browser_support.mjs'
import { setViewerDisplayMode, waitForSpectrumInk } from './legacy_desk_test_support.mjs'

const button = (scope, name) => scope.getByRole('button', { name, exact: true })
const settle = page => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))))

async function sampleFixture(page) {
  const profiles = await call(page, '/api/v1/devices/profiles')
  const simulator = profiles.find(profile => profile.transport === 'simulator')
  assert.ok(simulator)
  const frameCount = 3
  const method = await call(page, '/api/v1/methods', { name: 'FIX-MEASUREMENT', conditions: {
    simulation_model: 'method-peaks-v1',
    selected_ccds: [0], frame_count: frameCount, dark_frame_count: 0, sampling_period_seconds: 1, pre_excitation_seconds: 1,
    angle_exposures: [{ angle_deg: 0, start_frame: 1, end_frame: frameCount, storage_mode: 'full_interval' }]
  } })
  const line = JSON.parse(await readFile(new URL('./fixtures/station17-line.json', import.meta.url), 'utf8'))
  for (const wave of [line.wavelength_nm, 255]) {
    await call(page, `/api/v1/methods/${method.id}/lines`, { ...line, wavelength_nm: wave,
      actual_wavelength_nm: wave, background_offset_points: 20, lower_peak: 100, minimum_peak_ratio: 1.1 })
  }
  await call(page, `/api/v1/methods/${method.id}/publish`, {})
  let task = await call(page, '/api/v1/acquisitions/tasks', {
    task_kind: 'sample', name: 'FIX-SPECTRUM', sample_name: 'NEWVIEW', device_profile_id: simulator.id, method_id: method.id,
    burn_frame_count: frameCount, dark_frame_count: 0, pre_excitation_seconds: 0, countdown_seconds: 0, seed: 77, storage_mode: 'full_interval'
  })
  assert.equal(task.profile.transport, 'simulator')
  const root = `/api/v1/acquisitions/tasks/${task.id}`
  task = await call(page, root + '/start', {})
  for (let index = 0; index < 30 && task.status !== 'completed'; index++) task = await call(page, root + '/step', {})
  assert.equal(task.status, 'completed')
  const sample = task.samples[0].id
  const draft = (name, slow_mode) => call(page, '/api/v1/analyses/runs', { name, acquisition_sample_ids: [sample], slow_mode })
  return { a: await draft('FIX-A', false), b: await draft('FIX-B', true), sample, taskId: task.id, simulatorId: simulator.id, frameCount }
}

async function checkAnalysis(page, host, checks, { a, b }) {
  await page.evaluate(async ({ a, b }) => {
    const r = window.__fix
    const { AnalysisPage } = await import('/src/pages/analysis/AnalysisPage.tsx')
    Object.assign(r, { a, b, pending: [], steps: [], advancing: false })
    r.api.analysisRunSummaries = async () => [b, a]
    r.api.stepAnalysisRun = async (token, id, observation) => {
      if (r.advancing) throw new Error('Overlapping analysis steps')
      r.advancing = true
      try {
        r.steps.push(id)
        return await r.originals.stepAnalysisRun(token, id, observation)
      } finally {
        r.advancing = false
      }
    }
    r.mount(AnalysisPage, { initialView: 'raw', onViewChange: () => {}, onCurrentRunChange: run => { r.current = run },
      canExecute: true, canIntervene: true, canQuality: true, canCurve: true, canPrint: true, canReadMethods: true })
  }, { a, b })
  const batch = host.getByLabel('选择分析批次', { exact: true })
  const choose = run => batch.selectOption(String(run.id))
  // Switching locks the selector until the in-flight selection is closed.
  // Keep the old request unresolved to verify late success and failure ownership.
  const closePending = async () => {
    assert.ok(await batch.isDisabled())
    await button(host, '关闭样品分析').click()
    assert.equal(await batch.inputValue(), '')
  }
  const assertSelected = async (id, name) => {
    await page.waitForFunction(({ id, name }) => window.__fix.current?.id === id && window.__fix.current.name === name, { id, name })
    assert.equal(await batch.inputValue(), String(id))
    assert.ok((await batch.locator('option:checked').textContent()).includes(name))
  }
  await assertSelected(b.id, b.name)
  await page.evaluate(() => {
    const r = window.__fix
    r.api.analysisRun = (_t, id) => new Promise((resolve, reject) => r.pending.push({ id, resolve, reject }))
  })
  await choose(a)
  await closePending()
  await choose(b)
  await page.evaluate(() => {
    const r = window.__fix
    r.pending[1].resolve({ ...r.b, name: 'FIX-B-current' })
    r.pending[0].resolve({ ...r.a, name: 'STALE-A' })
  })
  await settle(page)
  await assertSelected(b.id, 'FIX-B-current')
  await choose(a)
  await closePending()
  await choose(b)
  await closePending()
  await choose(a)
  assert.deepEqual(await page.evaluate(() => window.__fix.pending.map(item => item.id)), [a.id, b.id, a.id, b.id, a.id])
  await page.evaluate(() => {
    const r = window.__fix
    r.pending[4].resolve({ ...r.a, name: 'FIX-A-current' })
    r.pending[2].resolve({ ...r.a, name: 'STALE-A' })
    r.pending[3].reject(new Error('OLD-ERROR'))
    r.api.analysisRun = r.originals.analysisRun
  })
  await settle(page)
  await assertSelected(a.id, 'FIX-A-current')
  assert.equal(await page.evaluate(() => window.__fix.toasts.includes('OLD-ERROR')), false)
  const plot = host.locator('.analysis-desk-spectrum')
  const start = button(host, '开始测量')
  await waitForSpectrumInk(plot)
  await calibrateOperatorDesk(page, host)
  await start.click()
  const calculation = page.getByRole('dialog', { name: '分析计算', exact: true })
  await calculation.getByText(/FIX-A.*测量已完成/).waitFor()
  const monitored = (await call(page, '/api/v1/analyses/options')).preferences.look_band
  const stepsA = Array(monitored ? 4 : 3).fill(a.id)
  assert.deepEqual(await page.evaluate(() => window.__fix.steps), stepsA)
  const completed = await call(page, `/api/v1/analyses/runs/${a.id}`)
  assert.equal(completed.status, 'completed')
  assert.equal(completed.line_results.length, 3)
  await button(calculation, '取消').click()
  checks.push('FIX-07/GAP-03: analysis A/B and A/B/A response ownership, old errors, sequential non-slow completion')

  await choose(b)
  await assertSelected(b.id, b.name)
  await waitForSpectrumInk(plot)
  await calibrateOperatorDesk(page, host)
  const firstLine = page.waitForResponse(response => new URL(response.url()).pathname === `/api/v1/analyses/runs/${b.id}/step`)
  await start.click()
  await firstLine
  await page.keyboard.press('Space')
  await host.locator('[aria-label="继续测量"]:enabled').waitFor()
  assert.equal(await host.locator('.analysis-desk-adjustment,.analysis-measurement-status').count(), 0)
  assert.equal(await batch.isDisabled(), true)
  assert.equal(await host.locator('.analysis-inline-review').count(), 0)
  assert.deepEqual(await page.evaluate(() => window.__fix.steps), [...stepsA, b.id])
  assert.equal((await call(page, `/api/v1/analyses/runs/${b.id}`)).status, 'paused')
  await button(host, '停止测量并关闭').click()
  await page.evaluate(() => {
    const r = window.__fix
    r.api.analysisRun = () => new Promise((_resolve, reject) => (r.unmountedReject = reject))
  })
  await choose(a)
  await page.waitForFunction(() => !!window.__fix.unmountedReject)
  await page.evaluate(() => window.__fix.root.render(null))
  await batch.waitFor({ state: 'detached' })
  await page.evaluate(() => window.__fix.unmountedReject(new Error('UNMOUNTED-ERROR')))
  await settle(page)
  assert.equal(await page.evaluate(() => window.__fix.toasts.includes('UNMOUNTED-ERROR')), false)
  checks.push('FIX-07/GAP-03: old slow draft pauses in place on the first line, unmounted request cannot display an old error')
}

async function checkDispersion(page, host, checks, { simulatorId }) {
  const root = '/api/v1/dispersion/tasks'
  const create = async (name, frames) => {
    const task = await call(page, root, { name, device_profile_id: simulatorId, ccd_indices: [0],
      frame_count: frames, dark_frame_count: 0, pre_excitation_seconds: 0 })
    assert.equal(task.profile.transport, 'simulator')
    return task
  }
  const stopTarget = await create('FIX-DISP-A', 10)
  const endpoint = `${root}/${stopTarget.id}`
  await page.evaluate(async () => {
    const r = window.__fix
    Object.assign(r.api, r.originals)
    const { DispersionPage } = await import('/src/pages/dispersion/DispersionPage.tsx')
    r.mountDispersion = view => r.mount(DispersionPage, { key: view, view, canWrite: true, canExecute: true })
    r.events = []
    r.api.stepDispersionTask = async (...args) => {
      r.events.push('step')
      const response = await r.originals.stepDispersionTask(...args)
      if (r.events.length === 1) await new Promise(resolve => { r.releaseStep = resolve })
      return response
    }
    r.api.stopDispersionTask = (...args) => {
      r.events.push('stop')
      return r.originals.stopDispersionTask(...args)
    }
    r.mountDispersion('capture')
  })
  await host.locator(`[data-task-id="${stopTarget.id}"] .task-open`).click()
  const desk = host.getByTestId('spectroscopy-console')
  await desk.getByLabel('色散谱带名', { exact: true }).fill(stopTarget.name)
  await button(desk, '试样摄谱').click()
  await page.waitForFunction(() => !!window.__fix.releaseStep)
  await button(desk, '停止摄谱').click()
  await settle(page)
  assert.deepEqual(await page.evaluate(() => window.__fix.events), ['step'])
  await page.evaluate(() => window.__fix.releaseStep())
  await host.locator('.legacy-capture-desk[data-status="stopped"]').waitFor()
  assert.equal((await call(page, endpoint)).status, 'stopped')
  await button(desk, '结束').click()
  await host.locator(`[data-task-id="${stopTarget.id}"]`).waitFor()
  assert.deepEqual(await page.evaluate(() => window.__fix.events), ['step', 'stop'])

  // Point editing now belongs to the saved curve. Its readout is one-based and the API stores zero-based points.
  let plot = await create('GAP-PLOT', 1)
  const band = `${root}/${plot.id}`
  plot = await call(page, band + '/start', {})
  for (let index = 0; index < 10 && plot.status !== 'completed'; index++) plot = await call(page, band + '/step', {})
  assert.equal(plot.status, 'completed')
  await page.evaluate(() => {
    const r = window.__fix
    Object.assign(r.api, r.originals)
    r.mountDispersion('curve')
  })
  const choose = async name => {
    const target = host.locator('.dispersion-task-list button').filter({ hasText: name })
    await target.click()
    await host.locator('.dispersion-task-list tr[aria-selected="true"]').filter({ hasText: name }).waitFor()
  }
  await choose('GAP-PLOT')
  const scope = host.locator('.dispersion-spectrum-view')
  await waitForSpectrumInk(scope)
  const strip = scope.locator('.legacy-grayscale')
  const span = () => strip.evaluate(el => Number(el.dataset.xMax) - Number(el.dataset.xMin))
  const zoom = button(scope, '横向放大')
  const full = await span()
  await zoom.click()
  const firstZoom = await span()
  assert.ok(firstZoom < full)
  const background = scope.locator('svg.spectrum-plot > .plot-background')
  const bounds = await background.boundingBox()
  await background.click({ position: { x: bounds.width * 0.75, y: bounds.height * 0.5 } })
  const readout = scope.locator('.legacy-plot-readout')
  const picked = await readout.textContent()
  assert.match(picked, /已锁定/)
  const point = Number(picked.match(/坐标：(\d+)/)[1]) - 1
  assert.ok(point > 0 && point < plot.layout.points_per_ccd)
  await zoom.click()
  assert.ok(await span() < firstZoom)
  assert.equal(await readout.textContent(), picked)
  const added = page.waitForResponse(response => new URL(response.url()).pathname === band + '/line-points')
  await button(host, '增加谱线').click()
  const response = await added
  assert.equal(response.status(), 201, await response.text())
  const line = await response.json()
  assert.equal(line.located_position, point)
  assert.equal(line.position_source, 'manual_point')
  const saved = host.locator(`tr[data-line-id="${line.id}"]`)
  await saved.waitFor()
  await choose('FIX-DISP-A')
  await saved.waitFor({ state: 'detached' })
  await choose('GAP-PLOT')
  await saved.waitFor()
  const restored = (await call(page, band)).lines.find(item => item.id === line.id)
  assert.equal(restored.located_position, point)
  assert.equal(restored.ccd_index, 0)
  checks.push('FIX-04: real dispersion line survives a band switch and stop waits for the pending frame exactly once')
  checks.push('GAP-04: locked point survives further zoom and its saved zero-based CCD position matches the readout')
}

async function checkLineRetry(page, host, checks) {
  const id = await page.evaluate(async () => {
    const r = window.__fix
    const { SpectralLinesPanel } = await import('/src/pages/methods/SpectralLinesPanel.tsx')
    const method = await r.api.createMethod(r.token, { name: 'FIX-DRAFT' })
    const methodOptions = await r.api.methodOptions(r.token)
    r.attempts = []
    r.api.createLine = async (...args) => {
      r.attempts.push(args[2])
      if (r.attempts.length === 1) throw new Error('FIX-SAVE-FAILED')
      return r.originals.createLine(...args)
    }
    r.mount(SpectralLinesPanel, {
      methodId: method.id, conditions: method.version.conditions, methodOptions, visible: true, copying: false,
      editorRef: null, methodActions: null, invalidLine: false, onCancelEdit: () => {}, onExit: () => {},
      importedStandards: false, canWrite: true, onBusyChange: () => {}, onChanged: async () => {}
    })
    return method.id
  })
  await host.locator('.spectral-line-card').first().waitFor()
  await button(host, '增加谱线').click()
  const input = host.getByLabel('理论波长 (nm)', { exact: true })
  await input.fill('260.1234')
  const save = button(host.locator('.spectral-actions'), '确定')
  await save.click()
  await host.getByText('FIX-SAVE-FAILED', { exact: true }).waitFor()
  assert.equal(await button(host, '增加谱线').isDisabled(), true)
  assert.equal(await host.locator('.spectral-line-card.active').count(), 0)
  assert.equal(await input.inputValue(), '260.1234')
  await save.click()
  const selected = host.locator('.spectral-line-card.active').filter({ hasText: '260.1234' })
  await selected.waitFor()
  const attempts = await page.evaluate(() => window.__fix.attempts)
  assert.equal(attempts.length, 2)
  assert.deepEqual(attempts[1], attempts[0])
  const lines = await call(page, `/api/v1/methods/${id}/lines`)
  const created = lines.lines.filter(line => line.wavelength_nm === 260.1234)
  assert.equal(created.length, 1)
  assert.equal(await selected.getAttribute('data-line-id'), created[0].id)
  checks.push('FIX-07: 260.1234 nm creation failure retains draft and retry selects exactly one saved line')
}

async function checkSpectra(page, host, checks, { sample, taskId, frameCount }) {
  const source = `/api/v1/spectra/sample:${sample}`
  const displayed = page.waitForResponse(response => {
    const url = new URL(response.url())
    return decodeURIComponent(url.pathname) === source && url.searchParams.get('intensity_mode') === 'legacy_2_0_2'
  })
  const stored = await page.evaluate(async ({ sample, taskId, frameCount }) => {
    const r = window.__fix
    Object.assign(r.api, r.originals)
    const { SpectrumViewerPage } = await import('/src/pages/spectra/SpectrumViewerPage.tsx')
    // This fixture has one-second cycles and no dark current. Its stored ADC
    // average provides an independent reference for the legacy float32 mean.
    const record = await r.api.spectrum(r.token, `sample:${sample}`, {
      ccd: 0, detail: 'summary', intensityMode: 'stored', exposureStart: 1, exposureEnd: frameCount
    })
    r.mount(SpectrumViewerPage, { initialFileGroup: `task:${taskId}`, initialRecordId: record.id, canExport: true })
    return record.ccd.points.map(point => point.value)
  }, { sample, taskId, frameCount })
  await host.locator('.spectrum-record-row[aria-selected="true"]').filter({ hasText: 'NEWVIEW' }).waitFor()
  await setViewerDisplayMode(host, 'single')
  await host.locator('.legacy-spectrum-banner').filter({ hasText: 'NEWVIEW' }).waitFor()
  await waitForSpectrumInk(host)
  const record = await (await displayed).json()
  assert.equal(record.intensity_mode, 'legacy_2_0_2')
  const values = record.ccd.points.map(point => point.value)
  assert.deepEqual(values, stored.map(Math.fround))
  const csvRequest = page.waitForRequest(request => decodeURIComponent(new URL(request.url()).pathname) === source + '/export')
  const csvDownload = page.waitForEvent('download')
  await button(host, '导出').click()
  const query = new URL((await csvRequest).url()).searchParams
  assert.equal(query.get('intensity_mode'), 'legacy_2_0_2')
  assert.deepEqual([query.get('exposure_start'), query.get('exposure_end')], ['1', String(frameCount)])
  const csv = await readFile(await (await csvDownload).path(), 'utf8')
  const [labels, ...rows] = csv.trim().split(/\r?\n/).map(row => row.split(','))
  assert.equal(labels[0], 'point_index')
  assert.equal(labels[4], 'value')
  assert.equal(values.length, 2048)
  assert.equal(rows.length, values.length)
  rows.forEach((row, index) => {
    assert.equal(Number(row[0]), index)
    assert.notEqual(row[4], '')
    assert.equal(Number(row[4]), values[index])
  })
  await button(host, '打印谱图').click()
  const dialog = page.getByRole('dialog', { name: '显示与打印', exact: true })
  await dialog.waitFor()
  const pdfRequest = page.waitForRequest(request => decodeURIComponent(new URL(request.url()).pathname) === source + '/print-pdf')
  const pdfDownload = page.waitForEvent('download')
  await button(dialog, '保存谱图 PDF').click()
  const print = (await pdfRequest).postDataJSON()
  assert.equal(print.intensity_mode, 'legacy_2_0_2')
  assert.deepEqual([print.exposure_start, print.exposure_end], [1, frameCount])
  const pdf = await readFile(await (await pdfDownload).path())
  assert.equal(pdf.subarray(0, 5).toString(), '%PDF-')
  assert.ok(pdf.length > 1000)
  if (process.env.API_BROWSER_OUTPUT)
    await host.screenshot({ path: path.join(process.env.API_BROWSER_OUTPUT, 'fixes-spectra.png') })
  checks.push('FIX-06: actual simulated sample is visible in spectrum viewer, all CSV points and PDF download verified')
}

export async function checkFixes(page, checks) {
  const fixture = await sampleFixture(page)
  await page.evaluate(async () => {
    const React = (await import('/node_modules/.vite/deps/react.js')).default
    const { createRoot } = (await import('/node_modules/.vite/deps/react-dom_client.js')).default
    const { ConfirmationContext } = await import('/src/components/ActionConfirmation.tsx')
    const { api } = await import('/src/api/index.ts')
    const host = document.createElement('div')
    host.id = 'fix-checks'
    // Context menus are portalled to the body and must sit above this test surface.
    host.style.cssText = 'position:fixed;inset:0;background:white;z-index:100;overflow:auto'
    // The real desks rely on .app-shell for fixed-height spectrum layout.
    document.querySelector('.app-shell').append(host)
    const root = createRoot(host), originals = { ...api }, token = sessionStorage.getItem('geospectrum.token')
    const toasts = []
    const onToast = message => toasts.push(message)
    const mount = (component, props) => root.render(React.createElement(ConfirmationContext.Provider,
      { value: async () => false }, React.createElement(component, { token, onToast, ...props })))
    window.__fix = { root, host, api, originals, token, toasts, mount }
  })
  const host = page.locator('#fix-checks')

  try {
    await checkAnalysis(page, host, checks, fixture)
    await checkDispersion(page, host, checks, fixture)
    await checkLineRetry(page, host, checks)
    await checkSpectra(page, host, checks, fixture)
  } catch (error) {
    const messages = await page.evaluate(() => window.__fix.toasts.slice(-5))
    console.error('Fix regression messages:', messages, (await host.innerText()).slice(0, 700))
    throw error
  } finally {
    await page.evaluate(() => {
      const r = window.__fix
      r.root.unmount()
      Object.assign(r.api, r.originals)
      r.host.remove()
      delete window.__fix
    })
  }
}
