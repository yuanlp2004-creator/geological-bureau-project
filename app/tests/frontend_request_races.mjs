import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'

export async function checkRequestRaces(page, checks) {
  const sourcesUrl = '**/api/v1/postprocessing/output-sources/reports'
  const sources = []
  await page.route(sourcesUrl, route => route.fulfill({ json: { sources } }))
  await page.evaluate(async () => {
    const reactModule = await import('/node_modules/.vite/deps/react.js')
    const React = reactModule.default ?? reactModule
    const clientModule = await import('/node_modules/.vite/deps/react-dom_client.js')
    const { createRoot } = clientModule.default ?? clientModule
    const { api } = await import('/src/api/index.ts')
    const { ReportsPage } = await import('/src/pages/reports/ReportsPage.tsx')
    const host = document.createElement('div')
    host.id = 'reliability-test'
    host.style.cssText = 'position:fixed;inset:0;z-index:99999;overflow:auto;background:white'
    document.body.append(host)
    const root = createRoot(host),
      originals = { ...api },
      pending = {}
    const defer = (key) =>
      new Promise((resolve, reject) => {
        pending[key] = (value) => {
          delete pending[key]
          if (value instanceof Error) reject(value)
          else resolve(value)
        }
      })
    const reports = [1, 2].map((id) => ({
      id,
      report_number: `RACE-${id}`,
      version: 1,
      status: 'confirmed',
      source_run_ids: [11],
      template_id: 1, arrangement: 'standard', filter: {},
      created_at: '2026-01-01', updated_at: '2026-01-01',
      model: { rows: [], runs: [], columns: [], arrangement: 'standard', filters: {} },
      model_sha256: 'test-hash'
    }))
    Object.assign(api, {
      analysisRuns: async () => [],
      reports: async () => reports.map(({ model, ...summary }) => summary),
      reportTemplates: async () => [],
      reportPrinters: async () => ({ printers: [] }),
      report: (_token, id) => defer(`report-${id}`),
      reportPreview: (_token, id) => defer(`preview-${id}`)
    })
    const token = sessionStorage.getItem('geospectrum.token')
    const props = { token, canWrite: true, canExecute: true, canExport: true, onToast: () => {} }
    const { ConfirmationContext } = await import('/src/components/ActionConfirmation.tsx')
    const mount = (component, input) => root.render(React.createElement(ConfirmationContext.Provider,
      { value: async () => false }, React.createElement(component, input)))
    const mountReports = (source, permissions) => mount(ReportsPage, { ...props, ...permissions, source, onSourceChange: () => {} })
    window.__race = { api, originals, pending, defer, reports, root, host, React, props, mount, mountReports }
    mountReports(null)
  })
  const host = page.locator('#reliability-test')
  const settle = () => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))))
  const selector = host.locator('.report-version-selector select')
  await selector.selectOption('1')
  await page.waitForFunction(() => !!window.__race.pending['report-1'])
  await selector.selectOption('2')
  await page.waitForFunction(() => !!window.__race.pending['report-2'])
  await page.evaluate(() => {
    const r = window.__race
    r.pending['report-2'](r.reports[1])
  })
  await page.evaluate(() => {
    const r = window.__race
    r.pending['report-1'](r.reports[0])
  })
  await settle()
  assert.equal(await selector.inputValue(), '2')
  await host.getByText('RACE-2 v1', { exact: true }).waitFor()
  assert.equal(await host.getByText('RACE-1 v1', { exact: true }).count(), 0)
  await host.getByRole('button', { name: '预览', exact: true }).click()
  await page.waitForFunction(() => !!window.__race.pending['preview-2'])
  await selector.selectOption('1')
  await page.evaluate(() => window.__race.pending['preview-2']('<p>obsolete preview</p>'))
  await settle()
  assert.equal(await host.getByRole('dialog').count(), 0)
  assert.equal(await selector.inputValue(), '1')
  checks.push('report detail and preview ignore responses from an earlier selection')

  await page.evaluate(() => window.__race.pending['report-1'](new Error('detail unavailable')))
  await host.getByRole('alert').getByText(/detail unavailable/).waitFor()
  assert.equal(await host.getByRole('button', { name: '预览', exact: true }).count(), 0)
  await host.getByRole('button', { name: '重试', exact: true }).click()
  await page.waitForFunction(() => !!window.__race.pending['report-1'])
  await page.evaluate(() => window.__race.pending['report-1'](window.__race.reports[0]))
  await host.getByText('RACE-1 v1', { exact: true }).waitFor()
  assert.equal(await host.getByRole('alert').count(), 0)
  const createPreview = host.getByRole('button', { name: '预览报告', exact: true })
  const noSource = host.getByText('尚未选择报告数据', { exact: true })
  await noSource.waitFor()
  assert.equal(await createPreview.count(), 0)
  const source = { kind: 'analysis', id: 11, status: 'completed', name: 'REPORT-RUN', sampleCount: 1 }
  sources.push({ kind: 'analysis', id: '11', record_id: 11, name: source.name, record_count: 1,
    method_name: 'REPORT-METHOD', method_version: 1 })
  await page.evaluate(input => window.__race.mountReports(input, { canReadAnalysis: false }), source)
  await settle()
  assert.equal(await noSource.isVisible(), true)
  assert.equal(await createPreview.count(), 0)
  await page.evaluate(input => window.__race.mountReports(input, { canWrite: false }), source)
  assert.equal(await createPreview.isDisabled(), true)
  checks.push('report detail retries and creation is unavailable without a readable source and write permission')
  await page.evaluate(() => {
    const r = window.__race
    r.reportCalls = []
    Object.assign(r.api, {
      reportTemplates: async () => [
        { id: 1, key: 'default-template', name: '默认模板', version: 1, enabled: true, schema: {} },
        { id: 2, key: 'test-template', name: '测试模板', version: 1, enabled: true, schema: {} }
      ],
      reportPrinters: async () => ({ printers: [{ name: 'printer-test', display_name: '测试打印机', virtual: true, system: false, default: true }] }),
      reportPreview: async () => '<p>report preview</p>',
      createReport: async (_token, payload) => {
        r.reportCalls.push({ action: 'create', payload })
        r.created = { ...r.reports[0], id: 3, report_number: payload.report_number, status: 'draft',
          template_id: 2, arrangement: payload.arrangement, filter: payload.filters }
        r.reports.push(r.created)
        return r.created
      },
      confirmReport: async (_token, id) => {
        r.reportCalls.push({ action: 'confirm', id })
        await r.defer('confirm')
        r.reports[2] = { ...r.created, status: 'confirmed' }
        return r.reports[2]
      },
      exportReport: async (_token, id, payload) => {
        r.reportCalls.push({ action: 'export', id, payload })
        return payload.format === 'pdf'
          ? { filename: 'result.pdf', content_base64: 'JVBERi10ZXN0', media_type: 'application/pdf' }
          : {}
      }
    })
    r.mountReports({ kind: 'analysis', id: 11, status: 'completed', name: 'REPORT-RUN', sampleCount: 1 })
  })
  await host.getByRole('button', { name: '刷新', exact: true }).click()
  await host.locator('[aria-label="报告数据"] option:checked').filter({ hasText: 'REPORT-RUN' }).waitFor({state:'attached'})
  await page.unroute(sourcesUrl)
  await host.locator('select').filter({ has: page.locator('option[value="test-template"]') }).selectOption('test-template')
  await host.getByLabel('报告编号（可选）', { exact: true }).fill('ORDER-9')
  await host.getByRole('button', { name: '交换排列', exact: true }).click()
  await host.getByLabel('样品筛选', { exact: true }).fill('S1')
  await host.getByLabel('元素筛选', { exact: true }).fill('Cu')
  await createPreview.click()
  const exportPdf = host.getByRole('button', { name: '确认并导出', exact: true })
  await exportPdf.waitFor()
  const download = page.waitForEvent('download')
  await exportPdf.click()
  await page.waitForFunction(() => !!window.__race.pending.confirm)
  assert.equal(await exportPdf.isDisabled(), true)
  assert.equal(await host.getByLabel('Windows 打印机', { exact: true }).isDisabled(), true)
  assert.equal(await page.evaluate(() => window.__race.reportCalls.length), 2)
  await page.evaluate(() => window.__race.pending.confirm())
  assert.equal((await download).suggestedFilename(), 'result.pdf')
  await host.getByLabel('Windows 打印机', { exact: true }).selectOption('printer-test')
  await host.getByRole('button', { name: '打印', exact: true }).click()
  await page.waitForFunction(() => window.__race.reportCalls.filter((call) => call.action === 'export').length === 2)
  const reportCalls = await page.evaluate(() => window.__race.reportCalls)
  assert.deepEqual(reportCalls[0].payload, {
    analysis_run_ids: [11],
    template_key: 'test-template',
    report_number: 'ORDER-9',
    arrangement: 'exchange',
    table_layout: 'legacy_matrix',
    filters: { sample_name: 'S1', element: 'Cu' }
  })
  assert.deepEqual(reportCalls[1], { action: 'confirm', id: 3 })
  assert.equal(reportCalls[2].id, 3)
  assert.deepEqual(reportCalls[2].payload, {
    format: 'pdf',
    download: true,
    printer_name: undefined,
    same_name_strategy: 'suffix'
  })
  assert.equal(reportCalls[3].payload.printer_name, 'printer-test')
  assert.equal(reportCalls[3].payload.format, 'print')
  assert.equal(reportCalls[3].payload.download, false)
  checks.push('report panels require a source and confirmation, then download PDF and print to the selected printer')

  const exampleLine = JSON.parse(await readFile(new URL('./fixtures/station17-line.json', import.meta.url), 'utf8'))
  await page.evaluate(async line => {
    const r = window.__race
    Object.assign(r.api, r.originals)
    const { SpectralLinesPanel } = await import('/src/pages/methods/SpectralLinesPanel.tsx')
    const a = await r.api.createMethod(r.props.token, { name: 'race-method-A' })
    const b = await r.api.createMethod(r.props.token, { name: 'race-method-B' })
    // The reference baseline has a fixed label. Exercise the two responses with visible analysis lines.
    for (const method of [a, b]) {
      await r.api.createLine(r.props.token, method.id, line)
    }
    r.linesA = await r.api.methodLines(r.props.token, a.id)
    r.linesB = await r.api.methodLines(r.props.token, b.id)
    r.linesA.lines.find(line => line.line_type === 'analysis').element = 'OLD_RESPONSE'
    r.linesB.lines.find(line => line.line_type === 'analysis').element = 'NEW_RESPONSE'
    r.api.methodLines = (_token, id) => r.defer(`lines-${id}`)
    r.methodA = a.id
    r.methodB = b.id
    const methodOptions = await r.api.methodOptions(r.props.token)
    r.mountMethod = (id) => r.mount(SpectralLinesPanel, {
      ...r.props, methodId: id, visible: true, copying: false, importedStandards: false, editorRef: null,
      methodOptions, conditions: (id === a.id ? a : b).version.conditions, onBusyChange: () => {}, onChanged: async () => {}
    })
    r.mountMethod(a.id)
  }, exampleLine)
  await page.waitForFunction(() => !!window.__race.pending[`lines-${window.__race.methodA}`])
  await page.evaluate(() => window.__race.mountMethod(window.__race.methodB))
  await page.waitForFunction(() => !!window.__race.pending[`lines-${window.__race.methodB}`])
  await page.evaluate(() => {
    const r = window.__race
    r.pending[`lines-${r.methodB}`](r.linesB)
  })
  await host.locator('strong[title^="NEW_RESPONSE"]').waitFor()
  await page.evaluate(() => {
    const r = window.__race
    r.pending[`lines-${r.methodA}`](r.linesA)
  })
  await settle()
  assert.equal(await host.locator('strong[title^="NEW_RESPONSE"]').isVisible(), true)
  assert.equal(await host.locator('strong[title^="OLD_RESPONSE"]').count(), 0)
  checks.push('method switch ignores the previous method line response')

  await page.evaluate(async () => {
    const r = window.__race
    Object.assign(r.api, r.originals)
    const { SpectroscopyWorkbench } = await import('/src/pages/acquisition/SpectroscopyWorkbench.tsx')
    const a = await r.api.createAcquisitionTask(r.props.token, {
      task_kind: 'evaporation',
      name: 'RACE-TASK-A',
      burn_frame_count: 3,
      pre_excitation_seconds: 0
    })
    const b = await r.api.createAcquisitionTask(r.props.token, {
      task_kind: 'evaporation',
      name: 'RACE-TASK-B',
      burn_frame_count: 3,
      pre_excitation_seconds: 0
    })
    r.taskA = a
    r.api.acquisitionTasks = async () => [r.taskA, b]
    r.api.acquisitionTask = async (_token, id) => id === a.id ? r.taskA : b
    r.api.startAcquisitionTask = async (_token, id) => {
      if (id !== a.id) throw new Error('Expected to start the selected task')
      r.taskA = { ...r.taskA, status: 'burn' }
      return r.taskA
    }
    r.api.stepAcquisitionTask = (_token, id) => r.defer(`step-${id}`)
    r.mount(SpectroscopyWorkbench, {
      mode: 'evaporation-acquisition',
      token: r.props.token,
      permissions: ['acquisition.read', 'acquisition.write', 'acquisition.execute'],
      entries: [],
      currentMethod: null,
      onNavigate: () => {},
      onViewSpectra: () => {},
      onLockChange: reason => { r.lock = reason },
      onToast: r.props.onToast
    })
  })
  const taskRow = (name) => host.getByRole('row').filter({ hasText: name })
  const enterTask = (name) => taskRow(name).getByRole('button', { name: '进入摄谱', exact: true })
  const console = host.getByTestId('spectroscopy-console')
  const returnToTasks = host.getByRole('button', { name: '结束', exact: true })
  await enterTask('RACE-TASK-A').click()
  await console.locator('.capture-task-caption').getByText('RACE-TASK-A', { exact: true }).waitFor()
  await console.getByRole('button', { name: '试样摄谱', exact: true }).click()
  await page.waitForFunction(() => !!window.__race.pending[`step-${window.__race.taskA.id}`])
  assert.equal(await returnToTasks.isDisabled(), true)
  assert.equal(await console.getByRole('button', { name: '隐藏摄谱窗口', exact: true }).isDisabled(), true)
  await page.waitForFunction(() => !!window.__race.lock)
  assert.equal(await taskRow('RACE-TASK-B').count(), 0)
  for (const label of ['单步', '连续采集', '停止连续'])
    assert.equal(await host.getByRole('button', { name: label, exact: true }).count(), 0)
  await page.evaluate(() => {
    const r = window.__race
    r.taskA = { ...r.taskA, status: 'completed', completed_repeats: 1 }
    r.pending[`step-${r.taskA.id}`](r.taskA)
  })
  await returnToTasks.click()
  await page.waitForFunction(() => !window.__race.lock)
  await enterTask('RACE-TASK-B').click()
  await console.locator('.capture-task-caption').getByText('RACE-TASK-B', { exact: true }).waitFor()
  checks.push('one-click acquisition locks task switching until completion and allows entry to the next task')
  await page.evaluate(() => {
    const r = window.__race
    r.root.unmount()
    Object.assign(r.api, r.originals)
    r.host.remove()
    delete window.__race
  })
}
