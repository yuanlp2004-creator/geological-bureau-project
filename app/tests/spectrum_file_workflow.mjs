import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { copyFile, readFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { call, navigate } from './contract_browser_support.mjs'
import { openViewerFiles, selectViewerFile, waitForSpectrumInk } from './legacy_desk_test_support.mjs'

export async function checkSpectrumFileWorkflows(page, data, checks, logIn) {
  const method = await call(page, '/api/v1/methods', { name: '谱文件流程验证' })
  const line = JSON.parse(await readFile(new URL('fixtures/station17-line.json', import.meta.url), 'utf8'))
  await call(page, `/api/v1/methods/${method.id}/lines`, line)
  await call(page, `/api/v1/methods/${method.id}/publish`, {})
  await call(page, `/api/v1/methods/${method.id}/open`, {})
  await page.reload()
  await page.getByTestId('workspace').waitFor()

  const legacy = fileURLToPath(new URL('../../Spec Source/Bin/DATA/', import.meta.url))
  const source = path.join(data, 'workflow.cdt')
  const previous = path.join(data, 'previous.cdt')
  await copyFile(path.join(legacy, '测试15-5_20170509_[1-18].cdt'), source)
  await copyFile(path.join(legacy, '测试15-5_20170509_[2-16].cdt'), previous)
  const prior = await call(page, '/api/v1/legacy-migration/open-file', { purpose: 'spectra', path: previous })
  const sha = createHash('sha256').update(await readFile(source)).digest('hex')
  assert.notEqual(sha, prior.source_sha256)
  const group = `raw:${sha}`
  const optionsUrl = '**/api/v1/legacy-migration/open-options'
  let optionReads = 0
  await page.route(optionsUrl, route => {
    switch (++optionReads) {
      case 1:
        return route.fulfill({ status: 503, json: { detail: 'internal setup detail' } })
      case 2:
        return route.fulfill({ json: { spectra: { extensions: null } } })
      default:
        return route.continue()
    }
  })
  const catalogRequests = []
  const watchCatalog = request => {
    const url = new URL(request.url())
    if (url.pathname.endsWith('/spectra/records') && url.searchParams.get('query') === sha) {
      catalogRequests.push({ file: url.searchParams.get('group'), offset: url.searchParams.get('offset') })
    }
  }
  page.on('request', watchCatalog)
  const viewer = page.getByTestId('spectrum-viewer-page')
  const initialRecords = url => url.pathname.endsWith('/spectra/records')
    && url.searchParams.get('group') === `raw:${prior.source_sha256}`
  const catalogGate = Promise.withResolvers()
  await page.route(initialRecords, async route => {
    await catalogGate.promise
    await route.continue()
  }, { times: 1 })
  const catalogStarted = page.waitForRequest(request => initialRecords(new URL(request.url())))
  try {
    await navigate(page, 'analysis-tests', '谱图查看', '[data-testid="spectrum-viewer-page"]')
    await catalogStarted
    const anchor = await viewer.locator('.legacy-view-rail > header').elementHandle()
    await anchor.click({ button: 'right' })
    const menu = page.getByRole('menu', { name: '谱文件菜单', exact: true })
    const openedMenu = await menu.elementHandle()
    catalogGate.resolve()
    await page.waitForFunction(anchor => !anchor.isConnected, anchor)
    await waitForSpectrumInk(viewer, { id: `raw:${prior.record_ids[0]}` })
    assert.ok(await openedMenu.evaluate(node => {
      const bounds = node.getBoundingClientRect()
      return node.isConnected && node.parentElement.matches('.app-shell') && document.activeElement === node
        && bounds.left >= 0 && bounds.top >= 0 && bounds.right <= innerWidth && bounds.bottom <= innerHeight
    }))
    await menu.getByRole('menuitem', { name: '选择谱文件', exact: true }).click()
    await viewer.getByRole('button', { name: '关闭选择谱文件' }).click()
  } finally {
    catalogGate.resolve()
  }
  checks.push('spectrum file menu retains its shell, viewport placement and focus when initial catalog replaces the clicked header')

  const open = page.getByRole('button', { name: '打开谱文件', exact: true })
  const retry = page.getByRole('button', { name: '重试读取文件选项' })
  for (const expectedOpenReads of [1, 2]) {
    await page.getByText('无法读取文件打开选项。', { exact: true }).waitFor()
    assert.equal(await open.count(), 0)
    assert.equal(await page.getByText('internal setup detail', { exact: true }).count(), 0)
    assert.equal(optionReads, expectedOpenReads)
    await retry.click()
  }
  await open.waitFor()
  assert.equal(await retry.count(), 0)
  assert.equal(optionReads, 3)
  await page.unroute(optionsUrl)
  checks.push('legacy open options: HTTP failure and malformed response fail closed, explicit retry recovers')

  const openSelectedFile = async () => {
    await open.click()
    await page.getByRole('textbox', { name: '打开谱文件路径' }).fill(source)
    const pending = page.waitForResponse(response => response.url().endsWith('/legacy-migration/open-file'), { timeout: 90000 })
    await page.getByRole('button', { name: '打开并保存', exact: true }).click()
    const response = await pending
    assert.ok(response.ok(), await response.text())
    const result = await response.json()
    const count = result.record_ids.length
    assert.ok(count > 100, 'the imported legacy file must exercise more than one page')
    await page.waitForFunction(count => document.querySelectorAll('.spectrum-viewer-page .spectrum-record-row').length === count, count)
    await waitForSpectrumInk(viewer, { id: `raw:${result.record_ids[0]}` })
    const expected = Array.from({ length: Math.floor(count / 100) + 1 }, (_, index) => ({ file: group, offset: String(index * 100) }))
    assert.deepEqual(catalogRequests, expected)
    catalogRequests.length = 0
    return result
  }
  const imported = await openSelectedFile()
  assert.equal(imported.source_sha256, sha)
  assert.equal((await openSelectedFile()).reused, true)
  checks.push(`legacy CDT import and same-file reopen use only the grouped catalog and retain all ${imported.record_ids.length} rows`)
  page.off('request', watchCatalog)

  const fileDialog = await openViewerFiles(viewer)
  await fileDialog.getByLabel('检索谱图', { exact: true }).fill('')
  await fileDialog.getByLabel('当前谱文件').locator(`option[value="raw:${prior.source_sha256}"]`).waitFor({ state: 'attached' })
  await fileDialog.getByRole('button', { name: '关闭选择谱文件' }).click()
  await selectViewerFile(viewer, `raw:${prior.source_sha256}`)
  await waitForSpectrumInk(viewer, { id: `raw:${prior.record_ids[0]}` })
  assert.equal(await viewer.getAttribute('data-source-sha'), prior.source_sha256)
  const canvas = viewer.locator('canvas.spectrum-canvas').first()
  const unzoomed = await canvas.getAttribute('data-x-end')
  await viewer.getByRole('button', { name: '横向放大', exact: true }).click()
  await page.waitForFunction(x => document.querySelector('.spectrum-viewer-page canvas.spectrum-canvas')?.dataset.xEnd !== x, unzoomed)
  const zoom = await canvas.getAttribute('data-x-end')
  await viewer.getByRole('button', { name: '关闭谱图查看', exact: true }).click()
  await navigate(page, 'analysis-tests', '谱图查看', '[data-testid="spectrum-viewer-page"]')
  await waitForSpectrumInk(viewer, { id: `raw:${prior.record_ids[0]}` })
  assert.equal(await viewer.getAttribute('data-source-sha'), prior.source_sha256)
  assert.equal(await canvas.getAttribute('data-x-end'), zoom)
  checks.push('file selection and settled zoom restore after leaving and reentering the viewer')

  const showPrintSettings = async activePage => {
    await activePage.getByRole('button', { name: '打印谱图', exact: true }).click()
    const dialog = activePage.getByRole('dialog', { name: '显示与打印' })
    await dialog.getByLabel('CCD 打印纸型').selectOption('A3')
    return dialog
  }
  let pending = page.waitForEvent('download')
  await page.getByRole('button', { name: '导出', exact: true }).click()
  let file = await pending
  assert.match(file.suggestedFilename(), /\.csv$/)
  assert.match(await readFile(await file.path(), 'utf8'), /point_index/)
  await file.delete()
  const printDialog = await showPrintSettings(page)
  pending = page.waitForEvent('download')
  await printDialog.getByRole('button', { name: '保存谱图 PDF' }).click()
  file = await pending
  assert.equal((await readFile(await file.path())).subarray(0, 5).toString(), '%PDF-')
  await file.delete()
  await printDialog.getByRole('button', { name: '关闭显示与打印' }).click()

  const role = await call(page, '/api/v1/roles', {
    name: 'spectrum-workflow-reader', permission_keys: ['methods.read', 'spectra.read']
  })
  await call(page, '/api/v1/users', {
    username: 'spectrum-reader', password: 'spectrum-test-password', role_ids: [role.id]
  })
  const readContext = await page.context().browser().newContext()
  try {
    const reader = await readContext.newPage()
    reader.setDefaultTimeout(15000)
    await reader.goto(new URL('/', page.url()).href)
    await logIn(reader, 'spectrum-reader', 'spectrum-test-password')
    const options = reader.waitForResponse(response => response.url().endsWith('/legacy-migration/open-options'))
    const outputs = []
    reader.on('request', request => {
      if (/\/(export|print-pdf)$/.test(new URL(request.url()).pathname)) outputs.push(request.url())
    })
    await navigate(reader, 'analysis-tests', '谱图查看', '[data-testid="spectrum-viewer-page"]')
    assert.deepEqual(await (await options).json(), {})
    await waitForSpectrumInk(reader.getByTestId('spectrum-viewer-page'))
    assert.equal(await reader.getByRole('button', { name: '打开谱文件' }).count(), 0)
    assert.equal(await reader.getByRole('button', { name: '重试读取文件选项' }).count(), 0)
    assert.equal(await reader.getByRole('button', { name: '导出', exact: true }).isDisabled(), true)
    const print = await showPrintSettings(reader)
    assert.equal(await print.getByRole('button', { name: '保存谱图 PDF' }).isDisabled(), true)
    assert.deepEqual(outputs, [])
  } finally {
    await readContext.close()
  }
  checks.push('real CSV and PDF downloads for the administrator; the read-only role can change view settings without output or legacy-open access')
}
