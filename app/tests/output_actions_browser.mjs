/** Real form, fetch-body and cancellation behaviour without a printer or a writable desktop. */
import assert from 'node:assert/strict'
import { withComponent } from './component_browser.mjs'

const common = `
  import { createRoot } from 'react-dom/client'
  const root = createRoot(document.getElementById('root'))
  window.notices = []
  window.saves = []
  const toast = message => window.notices.push(message)
  window.__TAURI__ = { core: { invoke: async (command, args) => {
    if (command === 'runtime_config') return null
    if (command !== 'save_export_file') throw new Error(command)
    window.saves.push(args.fileName)
    return args.fileName
  } } }
`

const settle = page => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))))
const notices = page => page.evaluate(() => window.notices)
const saves = page => page.evaluate(() => window.saves)

await withComponent(common + `
  import { FullTimeExportPanel } from './pages/postprocessing/FullTimeExportPanel'
  window.exportsSent = []
  window.fetch = async (url, options) => {
    if (url === '/api/v1/postprocessing/full-time') return Response.json({
      sources: [{ id: 'task:1', kind: 'sample', name: '批次', record_count: 1, burn_count: 10, created_at: '' }]
    })
    if (url !== '/api/v1/postprocessing/full-time/export') throw new Error(url)
    window.exportsSent.push(JSON.parse(options.body))
    if (!window.delayed) return new Response('xlsx')
    window.exportSignal = options.signal
    // Model a slow producer that ignores abort even after delivering HTTP headers.
    return new Response(new ReadableStream({
      start(controller) { window.finish = () => { if (!options.signal.aborted) controller.close() } },
      cancel() { window.cancelled = true }
    }))
  }
  window.render = token => token ? root.render(<FullTimeExportPanel token={token} canExport onToast={toast} />) : root.unmount()
  window.render('first')
`, async page => {
  const start = page.getByLabel('全时起始帧')
  const end = page.getByLabel('全时结束帧')
  const submit = page.getByRole('button', { name: '导出 Excel' })
  await page.waitForFunction(() => document.querySelector('[aria-label="全时结束帧"]')?.value === '10')
  for (const invalid of ['99', '', 'E', '1.1', '0']) {
    await end.fill('10')
    await end.fill(invalid)
    await end.blur()
    await submit.click()
    assert.equal(await end.inputValue(), invalid)
    assert.equal(await end.evaluate(element => element.validity.valid), false)
    assert.deepEqual(await page.evaluate(() => window.exportsSent), [])
  }
  await end.fill('7')
  await start.fill('2')
  await submit.click()
  await page.waitForFunction(() => window.notices.length === 1)
  assert.deepEqual(await page.evaluate(() => window.exportsSent), [{ source_id: 'task:1', start_frame: 2, end_frame: 7 }])
  assert.deepEqual(await saves(page), ['批次-全时数据.xlsx'])
  for (const session of ['second', null]) {
    await page.evaluate(() => { window.delayed = true; window.cancelled = false; window.finish = null })
    await submit.click()
    await page.waitForFunction(() => Boolean(window.finish))
    await page.evaluate(value => window.render(value), session)
    await page.waitForFunction(() => window.cancelled && window.exportSignal.aborted)
    await page.evaluate(() => window.finish())
    await settle(page)
    assert.deepEqual(await saves(page), ['批次-全时数据.xlsx'])
    assert.deepEqual(await notices(page), ['已导出 1 条记录的全时数据'])
  }
})

await withComponent(common + `
  import { IntensityOutput } from './pages/analysis/IntensityOutput'
  window.timers = []
  const timer = window.setTimeout.bind(window)
  window.setTimeout = (fn, ms, ...args) => { window.timers.push(ms); return timer(fn, ms, ...args) }
  window.fetch = async (url, options) => {
    if (url !== '/api/v1/analyses/runs/3/intensity-output') throw new Error(url)
    const data = JSON.parse(options.body)
    if (window.statusToReturn === 'error') return Response.json({ detail: '打印机不可用' }, { status: 400 })
    if (window.hold) await new Promise(resolve => { window.resume = resolve })
    const files = []
    if (data.print_intensity) files.push({ filename: 'spool.pdf', media_type: 'application/pdf', content_base64: 'eA==' })
    if (data.save_intensity) files.push({ filename: 'output.pdt', media_type: 'application/json', content_base64: 'eA==' })
    if (data.print_to_text) files.push({ filename: 'output.txt', media_type: 'text/plain', content_base64: 'eA==' })
    return Response.json({ print_job: data.print_intensity ? { status: window.statusToReturn } : null, files })
  }
  root.render(<IntensityOutput token="a" runId={3} canPrint canSaveMethod canExecute presentation="report" onToast={toast} />)
`, async page => {
  const print = page.getByRole('button', { name: '打印', exact: true })
  for (const [status, expected] of [
    ['cancelled', '已取消 Windows 打印'], ['queued', '打印已提交到 Windows 队列'],
    ['failed', '打印失败'], ['unknown', '打印结果未确认'], ['error', '打印机不可用'],
  ]) {
    await page.evaluate(value => {
      window.statusToReturn = value
      window.hold = value === 'queued'
      window.notices.length = 0
      window.timers.length = 0
    }, status)
    await print.click()
    if (status === 'queued') {
      await page.waitForFunction(() => Boolean(window.resume))
      assert.equal(await print.isDisabled(), true)
      assert.deepEqual(await notices(page), [])
      await page.evaluate(() => window.resume())
    }
    await page.waitForFunction(() => window.notices.length === 1)
    assert.ok((await notices(page))[0].includes(expected), JSON.stringify(await notices(page)))
    assert.ok(await page.evaluate(() => window.timers.includes(300000)))
    assert.deepEqual(await saves(page), [])
  }
  await page.evaluate(() => { window.statusToReturn = 'cancelled'; window.notices.length = 0 })
  await page.getByLabel('打印强度').check()
  await page.getByRole('button', { name: '执行所选输出' }).click()
  await page.waitForFunction(() => window.notices.length === 1)
  assert.deepEqual(await saves(page), ['output.pdt'])
  assert.deepEqual(await notices(page), ['已取消 Windows 打印。共 1 个文件，已保存 1 个'])
  await page.getByRole('button', { name: '文本', exact: true }).click()
  await page.waitForFunction(() => window.notices.length === 2)
  assert.deepEqual(await saves(page), ['output.pdt', 'output.txt'])
  assert.doesNotMatch((await notices(page))[1], /打印/)
})

// The calculation dialog, raw results and data-processing tab share a batch.
// Navigation must invalidate the old save prompts without reissuing a print.
await withComponent(common + `
  import { IntensityOutput } from './pages/analysis/IntensityOutput'
  import { AnalysisCalculationDialog } from './pages/analysis/AnalysisCalculationDialog'
  import { IntensityExportPanel } from './pages/postprocessing/IntensityExportPanel'
  const defaults = { print_intensity: true, save_intensity: true, save_positions: false, print_to_text: true }
  const busyChanged = () => {}
  window.draw = (view, token = 'a') => {
    const props = { token, runId: 3, canPrint: true, canExecute: true, canSaveMethod: true, defaults }
    root.render(view === 'analysis' ? <IntensityOutput {...props} onToast={toast} /> :
      view === 'dialog' ? <AnalysisCalculationDialog {...props} runName="批次" onClose={() => {}}
        onDefaultsSaved={() => {}} onConfirm={message => { toast(message); root.render(null) }} /> :
      <IntensityExportPanel {...props} hidden={view === 'hidden'} disabled={false} onBusyChange={busyChanged} onToast={toast} />)
  }
  window.submitted = []
  const invoke = window.__TAURI__.core.invoke
  window.__TAURI__.core.invoke = async (cmd, args) => {
    const result = await invoke(cmd, args)
    if (result === 'table.txt' && window.failText) {
      window.failText = false
      throw new Error('文本保存失败')
    }
    return result
  }
  window.fetch = async (url, options) => {
    if (url.endsWith('/printers')) return Response.json({printers:[{name:'fake',display_name:'fake',default:true}]})
    if (!url.endsWith('/runs/3/intensity-output')) throw new Error(url)
    const data = JSON.parse(options.body)
    window.submitted.push(data)
    if (window.hold) await new Promise(resolve => { window.release = resolve })
    if (window.job === 'truncated') return new Response('{')
    const files = []
    const add = (filename, media_type) => files.push({ filename, media_type, content_base64:'eA==' })
    if (data.save_intensity) add('run.pdt', 'application/json')
    if (data.print_to_text) add('table.txt', 'text/plain')
    if (data.export_format === 'pdf' || data.print_intensity) add('table.pdf', 'application/pdf')
    return Response.json({ files, print_job: window.job ? { status: window.job } : null })
  }
  window.hold = true
  window.draw('analysis')
`, async page => {
  const submit = page.getByRole('button', { name: '执行所选输出' })
  const print = page.getByRole('button', { name: '打印', exact: true })
  const confirm = page.getByRole('button', { name: '确定' })
  await page.waitForFunction(() => document.querySelectorAll('input:checked').length === 3)
  await submit.click()
  await page.waitForFunction(() => Boolean(window.release))
  await page.evaluate(() => window.draw('data'))
  await page.waitForFunction(() => document.querySelector('select')?.value === 'fake')
  assert.ok(await print.isDisabled())
  await page.evaluate(() => window.draw('analysis'))
  assert.ok(await submit.isDisabled())
  await page.evaluate(() => window.draw('analysis', 'b'))
  await settle(page)
  assert.ok(await submit.isEnabled())
  await page.evaluate(() => { window.hold = false; window.release() })
  await settle(page)
  assert.deepEqual(await saves(page), [])
  assert.deepEqual(await notices(page), [])
  assert.equal(await page.evaluate(() => window.submitted.length), 1)
  await page.evaluate(() => window.draw('data'))
  for (const [job, message] of [['queued', '已提交到 Windows 队列'], ['cancelled', '已取消 Windows 打印'],
    ['failed', '打印失败'], [null, '打印结果未确认']]) {
    await page.evaluate(value => { window.job = value; window.notices.length = 0 }, job)
    await print.click()
    await page.waitForFunction(() => window.notices.length === 1)
    assert.ok((await notices(page))[0].includes(message))
  }
  await page.evaluate(() => { window.job = 'truncated'; window.notices.length = 0 })
  await print.click()
  await page.getByRole('alert').waitFor()
  assert.match(await page.getByRole('alert').textContent(), /打印结果未确认/)
  await page.evaluate(() => { window.job = null; window.hold = true; window.release = null })
  await page.getByRole('button', { name: 'PDF' }).click()
  await page.waitForFunction(() => Boolean(window.release))
  await page.evaluate(() => window.draw('hidden'))
  await settle(page)
  await page.evaluate(() => { window.hold = false; window.release() })
  await settle(page)
  assert.deepEqual(await saves(page), [])
  assert.deepEqual(await notices(page), [])
  for (const [job, message] of [['queued', '已提交到 Windows 队列'], ['cancelled', '已取消 Windows 打印'],
    ['failed', '打印失败'], [null, '打印结果未确认']]) {
    await page.evaluate(value => {
      window.job = value; window.failText = value === 'queued'
      window.notices.length = window.saves.length = window.submitted.length = 0
      window.draw('dialog')
    }, job)
    await confirm.click()
    if (job === 'queued') {
      const error = page.getByRole('alert')
      await error.waitFor()
      assert.match(await error.textContent(), /已提交到 Windows 队列.*文本保存失败/)
      await confirm.click()
    }
    await page.waitForFunction(() => window.notices.length === 1)
    assert.ok((await notices(page))[0].includes(message))
    assert.match((await notices(page))[0], /共 2 个文件，已保存 2 个/)
    assert.equal(await page.evaluate(() => window.submitted.length), 1)
    assert.deepEqual(await saves(page), job === 'queued' ? ['run.pdt', 'table.txt', 'table.txt'] : ['run.pdt', 'table.txt'])
  }
  await page.evaluate(() => { window.job = 'truncated'; window.draw('dialog') })
  await confirm.click()
  await page.getByRole('alert').waitFor()
  assert.match(await page.getByRole('alert').textContent(), /打印结果未确认/)
  assert.ok(await confirm.isDisabled())
})

await withComponent(common + `
  import { UsersPage } from './pages/auth/UsersPage'
  let enabled = 1
  let reads = 0
  window.changes = []
  window.fetch = async (url, options) => {
    if (url === '/api/v1/capabilities') return Response.json({ capabilities: [] })
    if (url === '/api/v1/roles') return Response.json([])
    if (url === '/api/v1/users/2' && options.method === 'PATCH') {
      const value = JSON.parse(options.body).enabled
      window.changes.push(value)
      enabled = Number(value)
      return Response.json({ id: 2, updated: true })
    }
    if (url !== '/api/v1/users') throw new Error(url)
    const users = [{ id: 2, username: 'test', roles: [], role_ids: [], enabled, created_at: '', updated_at: '' }]
    if (++reads === 2) await new Promise(resolve => { window.release = resolve })
    if (window.failRefresh) return Response.json({ detail: '刷新请求失败' }, { status: 500 })
    return Response.json(users)
  }
  root.render(<UsersPage token="test" currentUser={{ id: 1, username: 'admin', permissions: ['users.write'], roles: [] }} onToast={toast} />)
`, async page => {
  const stop = page.getByTitle('停用用户')
  const enable = page.getByTitle('启用用户')
  await stop.waitFor()
  await page.getByRole('button', { name: '刷新', exact: true }).click()
  await page.waitForFunction(() => Boolean(window.release))
  await stop.click()
  await page.waitForFunction(() => window.notices.length === 1)
  await enable.waitFor()
  await page.evaluate(() => window.release())
  await settle(page)
  assert.equal(await enable.count(), 1)
  assert.deepEqual(await notices(page), ['用户状态已更新'])
  await page.evaluate(() => { window.failRefresh = true })
  await enable.click()
  await page.waitForFunction(() => window.notices.length === 2)
  assert.equal(await stop.count(), 1)
  assert.deepEqual(await page.evaluate(() => window.changes), [false, true])
  assert.deepEqual(await notices(page), ['用户状态已更新', '用户状态已更新，但列表刷新失败，请重新刷新。'])
})

await withComponent(`
  import { createRoot } from 'react-dom/client'
  import { OpenLegacyFile } from './components/OpenLegacyFile'
  const root = createRoot(document.getElementById('root'))
  window.opened = []
  window.calls = []
  window.__TAURI__ = { core: { invoke: async command => {
    if (command === 'runtime_config') return null
    if (command === 'select_legacy_files') return [window.path]
    throw new Error(command)
  } } }
  window.fetch = async (url, options) => {
    if (url.endsWith('/open-options')) return Response.json({ reports: { extensions: ['dat'] }, 'full-time': { extensions: ['cmt'] } })
    if (url.endsWith('/work-directory')) return Response.json({ directory: '' })
    if (url.endsWith('/open-work-file')) return Response.json({ legacy: true })
    if (!url.endsWith('/open-file')) throw new Error(url)
    window.calls.push(JSON.parse(options.body))
    return new Response('{"run_id":', { headers: { 'Content-Type': 'application/json' } })
  }
  window.show = (purpose, path) => {
    window.path = path
    root.render(<OpenLegacyFile token="test" purpose={purpose} onOpened={result => window.opened.push(result)} />)
  }
`, async page => {
  for (const [purpose, path] of [['reports', 'test.dat'], ['full-time', 'test.cmt']]) {
    await page.evaluate(([kind, name]) => window.show(kind, name), [purpose, path])
    const panel = page.locator(`[data-purpose="${purpose}"]`)
    await panel.getByRole('button', { name: '打开文件' }).click()
    const message = await panel.getByRole('alert').innerText()
    assert.match(message, /未能确认操作结果/)
    assert.doesNotMatch(message, /JSON|SyntaxError/)
    assert.deepEqual(await page.evaluate(() => window.opened), [])
  }
  assert.deepEqual(await page.evaluate(() => window.calls), [
    { purpose: 'reports', path: 'test.dat' }, { purpose: 'full-time', path: 'test.cmt' },
  ])
})
