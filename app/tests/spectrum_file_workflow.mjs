import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { copyFile, readFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { call, navigate, setWorkspaceTheme } from './contract_browser_support.mjs'
import { openViewerFiles, selectViewerFile, setViewerDisplayMode, waitForSpectrumInk } from './legacy_desk_test_support.mjs'

async function checkConcentrationPreview(page, viewer, method, line) {
  const viewport = page.viewportSize()
  const theme = await page.locator('html').getAttribute('data-theme')
  const records = viewer.locator('.spectrum-record-row')
  const toggle = records.nth(1).getByRole('button', { name: /元素浓度/ })
  const panel = viewer.getByRole('region', { name: /估算浓度/ })
  const refresh = page.getByRole('button', { name: '刷新', exact: true })
  const url = '**/api/v1/spectra/*/concentrations'
  const base = { element: 'Cu', wavelength_nm: 324.754, unit: 'ug/g', decimal_places: 2, concentration: 4, peak_found: true }
  const preview = (...rows) => ({ json: { method_name: '预览验证', method_version: 2,
    rows: rows.map((row, index) => ({ ...base, line_id: String(index), ...row })) } })
  const stale = Promise.withResolvers()
  const released = Promise.withResolvers()
  let requests = 0
  await page.route(url, async route => {
    switch (++requests) {
      case 1: return route.fulfill({ status: 503, json: { detail: { message: '暂时无法载入曲线' } } })
      case 2: return route.fulfill(preview(
        {},
        { element: 'Fe', wavelength_nm: 248.327, concentration: 99, range_status: 'above', range_limited: true,
          quantitative_signal: 120, range_min: 0, range_max: 100, code: 'analysis_curve_out_of_range' },
        { element: 'Fe', wavelength_nm: 259.94, range_status: 'below', range_limited: true, code: 'analysis_curve_out_of_range' },
        { element: 'Zn', content_status: 'above', range_status: 'within', code: 'analysis_content_out_of_range' },
        { element: 'Ni', content_status: 'below', code: 'analysis_content_out_of_range' },
        { element: 'Mn', peak_found: false, concentration: null, message: '未达到方法阈值' },
        { element: 'Pb', code: 'analysis_internal_standard_missing', concentration: null, message: '内标净强度不足' },
        { element: 'Ag', code: 'analysis_curve_points_insufficient', concentration: null, message: '有效的标准点不足' },
      ))
      case 3:
        await stale.promise
        try { await route.fulfill(preview({ concentration: 88 })) } finally { released.resolve() }
        break
      default: return route.fulfill(preview({ concentration: 8 }))
    }
  })
  try {
    await page.setViewportSize({ width: 1060, height: 680 })
    await toggle.click()
    await panel.getByText('请求失败').waitFor()
    assert.match(await panel.getByRole('status').getAttribute('title'), /暂时无法载入曲线.*刷新/)
    await refresh.click()
    await panel.getByText('标准点不足').waitFor()
    assert.equal(await records.first().getAttribute('aria-selected'), 'true')
    assert.equal(await toggle.getAttribute('aria-expanded'), 'true')
    const lines = panel.getByRole('listitem')
    assert.deepEqual(await lines.allTextContents(), [
      'Cu4.00 ug/g', 'Fe 248.327 nm信号高于上限（封顶）', 'Fe 259.94 nm信号低于下限（限低）',
      'Zn4.00 ug/g含量高于上限', 'Ni4.00 ug/g含量低于下限', 'Mn未检出峰', 'Pb内标无效', 'Ag标准点不足',
    ])
    assert.match(await lines.nth(1).getAttribute('title'), /定量信号 120.*范围 0 – 100.*按旧版规则封顶的兼容值 99\.00 ug\/g，仅供参考/s)
    assert.match(await lines.nth(2).getAttribute('title'), /按旧版规则限低的兼容值 4\.00 ug\/g/)
    assert.match(await lines.nth(5).getAttribute('aria-label'), /未达到方法阈值/)
    assert.match(await lines.nth(6).getAttribute('title'), /内标净强度不足/)
    for (const size of [{ width: 1060, height: 680 }, { width: 1440, height: 900 }]) {
      await page.setViewportSize(size)
      await setWorkspaceTheme(page, size.width === 1060 ? 'light' : 'dark')
      assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth + 1))
      assert.equal(await panel.evaluate(node => new Set([node, node.querySelector('.spectrum-concentration-warning'),
        node.querySelector('.spectrum-concentration-error')].map(el => getComputedStyle(el).color)).size), 3)
      assert.ok(await toggle.evaluate(node => {
        const rect = node.getBoundingClientRect(), icon = node.querySelector('svg').getBoundingClientRect()
        return icon.width > 0 && Math.abs(icon.left + icon.right - rect.left - rect.right) < 2
      }))
      if (process.env.API_BROWSER_OUTPUT) await viewer.locator('.spectrum-records').screenshot({
        path: path.join(process.env.API_BROWSER_OUTPUT, `concentration-mock-${size.width}.png`),
      })
    }
    const pending = page.waitForRequest(url)
    await refresh.click()
    await pending
    await panel.getByRole('status', { name: '正在计算浓度' }).waitFor()
    await refresh.click()
    await panel.getByText('8.00 ug/g').waitFor()
    stale.resolve()
    await released.promise
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
    assert.equal(await panel.textContent(), 'Cu8.00 ug/g')
    assert.equal(requests, 4)
    await toggle.click()
    assert.equal(await panel.count(), 0)
  } finally {
    stale.resolve()
    await page.unroute(url)
    await setWorkspaceTheme(page, theme)
    await page.setViewportSize(viewport)
  }
  const reply = page.waitForResponse(url)
  await toggle.click()
  const real = await reply
  const body = await real.json()
  assert.equal(real.status(), 200)
  assert.equal(body.rows[0].code, 'analysis_frame_peak_missing')
  await panel.getByText('未检出峰').waitFor()
  const reason = await panel.getByRole('listitem').getAttribute('title')
  assert.ok(reason.includes(body.method_name) && reason.includes(body.rows[0].message))
  if (process.env.API_BROWSER_OUTPUT) await viewer.locator('.spectrum-records').screenshot({
    path: path.join(process.env.API_BROWSER_OUTPUT, 'concentration-real-cdt.png'),
  })
  const group = await viewer.getAttribute('data-file-group')
  const switchMethod = async id => {
    await page.getByRole('button', { name: '切换当前方法' }).click()
    await page.getByLabel('选择要打开的方法').selectOption(String(id))
    await page.getByRole('button', { name: '打开所选方法' }).click()
    await page.locator('.method-open-dialog').waitFor({ state: 'detached' })
    await waitForSpectrumInk(viewer)
    assert.equal(await panel.count(), 0)
  }
  const other = await call(page, '/api/v1/methods', { name: '谱图预览切换验证' })
  await call(page, `/api/v1/methods/${other.id}/lines`, { ...line, element: 'Zn' })
  await call(page, `/api/v1/methods/${other.id}/publish`, {})
  await switchMethod(other.id)
  await selectViewerFile(viewer, group)
  await waitForSpectrumInk(viewer)
  await toggle.click()
  await panel.getByText('Zn', { exact: true }).waitFor()
  assert.ok((await panel.getByRole('listitem').getAttribute('title')).includes(other.name))
  await switchMethod(method.id)
}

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
  const previousSha = createHash('sha256').update(await readFile(previous)).digest('hex')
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
  await page.addLocatorHandler(viewer.getByRole('dialog', { name: '谱文件与当前方法不符' }), dialog =>
    dialog.getByRole('button', { name: '继续查看' }).click())
  const toolbarIcons = (scope, name) => scope.getByRole('toolbar', { name, exact: true })
    .locator('[data-spectroscopy-icon]').evaluateAll(icons => icons.map(icon => icon.dataset.spectroscopyIcon))
  const lineIcons = ['sample-input', 'reference-correction', 'line-correction', 'close']
  const imageIcons = ['previous-band','next-band','previous-ccd','next-ccd','select-ccd','crosshair','box-zoom',
    'fit','scale-1','scale-4','scale-10','zoom-x-in','zoom-x-out','zoom-y-in','zoom-y-out','reset-y']
  const singleImageIcons = [...imageIcons.slice(0, 7), 'pan', ...imageIcons.slice(7), 'print']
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
    assert.equal(await viewer.locator('.legacy-multi-point-table').count(), 1)
    assert.equal(await viewer.getByLabel('曝光区间', { exact: true }).count(), 0)
    assert.deepEqual(await toolbarIcons(viewer, '谱线与曝光操作'), lineIcons)
    assert.deepEqual(await toolbarIcons(viewer, '图像查看工具'), imageIcons)
    assert.deepEqual(await toolbarIcons(viewer, '样品列表操作'), ['sample-list-input','sample-list-clear','multi-view','record-lock'])
    assert.equal(await viewer.getByRole('button', { name: /^(开始测量|暂停测量)$/ }).count(), 0)
    for (const name of ['上一条记录', '上一 CCD', '横向缩小', '纵向缩小', '纵向还原']) {
      assert.equal(await viewer.getByRole('button', { name, exact: true }).isDisabled(), true)
    }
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
    await page.waitForFunction(count => document.querySelectorAll('.spectrum-viewer-page .spectrum-record-row').length === count, count, { timeout: 90000 })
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

  await checkConcentrationPreview(page, viewer, method, line)
  await waitForSpectrumInk(viewer, { id: `raw:${prior.record_ids[0]}` })
  checks.push('concentration preview distinguishes signal and content limits, preserves selection and retries without stale results')
  checks.push('real CDT reports missing peak with reason and reopens with the newly selected method after a switch')

  const showPrintSettings = async activePage => {
    await setViewerDisplayMode(activePage.getByTestId('spectrum-viewer-page'), 'single')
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
  await viewer.getByRole('button', { name: '多样查看', exact: true }).click()
  await page.getByText('当前只选定了单个记录，按住 Shift 选择连续记录，或按住 Ctrl 逐条选择', { exact: true }).first().waitFor()
  await viewer.locator('.spectrum-record-row').nth(1).click({ modifiers: ['Control'] })
  await waitForSpectrumInk(viewer, { lines: 2 })
  await viewer.getByRole('button', { name: '多样查看', exact: true }).click()
  await waitForSpectrumInk(viewer, { lines: 2 })
  const printDialog = await showPrintSettings(page)
  assert.deepEqual(await toolbarIcons(viewer, '图像查看工具'), singleImageIcons)
  assert.deepEqual(await toolbarIcons(viewer, '样品列表操作'), ['sample-list-input','sample-list-clear','record-lock'])
  assert.equal(await viewer.getByLabel('曝光区间', { exact: true }).count(), 0)
  pending = page.waitForEvent('download')
  await printDialog.getByRole('button', { name: '保存谱图 PDF' }).click()
  file = await pending
  assert.equal((await readFile(await file.path())).subarray(0, 5).toString(), '%PDF-')
  await file.delete()
  await printDialog.getByRole('button', { name: '关闭显示与打印' }).click()
  await viewer.getByRole('button', { name: '适合图像', exact: true }).click()
  await viewer.getByRole('button', { name: '横向放大', exact: true }).click()
  await viewer.getByRole('button', { name: '滚动工具', exact: true }).click()
  const startingPoint = await canvas.getAttribute('data-x-start')
  const drag = async locator => {
    const bounds = await locator.boundingBox()
    await page.mouse.move(bounds.x + bounds.width * 0.4, bounds.y + bounds.height * 0.4)
    await page.mouse.down()
    await page.mouse.move(bounds.x + bounds.width * 0.55, bounds.y + bounds.height * 0.4, { steps: 5 })
    await page.mouse.up()
  }
  await drag(viewer.locator('svg.spectrum-plot .plot-background').first())
  assert.equal(await canvas.getAttribute('data-x-start'), startingPoint)
  await drag(viewer.getByRole('img', { name: '灰度谱带' }))
  await page.waitForFunction(old => document.querySelector('.spectrum-viewer-page canvas.spectrum-canvas')?.dataset.xStart !== old, startingPoint)
  await setViewerDisplayMode(viewer, 'multi')
  checks.push('legacy CDT opens in multi view; explicit multi loads two bands and single mode adds the grayscale scroll and print controls')

  const firstId = `raw:${prior.record_ids[0]}`
  const nextId = `raw:${prior.record_ids[1]}`
  const recordRows = viewer.locator('.spectrum-record-row')
  const recordPath = (id, action = '') => `/api/v1/spectra/${encodeURIComponent(id)}${action}`
  const hold = async (pathname, fulfill) => {
    const entered = Promise.withResolvers()
    const release = Promise.withResolvers()
    const matches = url => url.pathname.toLowerCase() === pathname.toLowerCase()
    await page.route(matches, async route => {
      entered.resolve()
      await release.promise
      if (fulfill) await route.fulfill(fulfill)
      else await route.continue()
    }, { times: 1 })
    return {
      entered: Promise.race([entered.promise, new Promise((_, reject) => {
        const timeout = setTimeout(() => reject(new Error('未截获预期请求 ' + pathname)), 20000)
        entered.promise.then(() => clearTimeout(timeout))
      })]),
      async finish() {
        const responded = page.waitForResponse(response => matches(new URL(response.url())))
        release.resolve()
        assert.equal(await (await responded).finished(), null)
        await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
      },
    }
  }

  const slowDetail = await hold(recordPath(nextId))
  await recordRows.nth(1).click()
  await slowDetail.entered
  await recordRows.first().click()
  await waitForSpectrumInk(viewer, { id: firstId })
  await slowDetail.finish()
  await waitForSpectrumInk(viewer, { id: firstId })

  const slowCalibration = await hold(recordPath(firstId, '/calibration'), {
    status: 422, json: { detail: { code: 'outdated_calibration', message: '迟到校正结果' } },
  })
  await viewer.locator('button[aria-label="校参考线"]:enabled').focus()
  await page.keyboard.press('F5')
  await slowCalibration.entered
  await recordRows.nth(1).click()
  await waitForSpectrumInk(viewer, { id: nextId })
  await slowCalibration.finish()
  assert.equal(await page.getByText('迟到校正结果', { exact: true }).count(), 0)
  assert.equal(await viewer.getByRole('button', { name: '校参考线', exact: true }).isEnabled(), true)

  const calibrate = async (workbench, scope, key) => {
    const label = scope === 'reference' ? '校参考线' : '校正谱线'
    await workbench.locator(`button[aria-label="${label}"]:enabled`).waitFor()
    const button = workbench.getByRole('button', { name: label, exact: true })
    await button.focus()
    const waiting = page.waitForResponse(response => new URL(response.url()).pathname.endsWith('/calibration')
      && response.request().method() === 'POST' && response.request().postDataJSON().scope === scope)
    await page.keyboard.press(key)
    const response = await waiting
    assert.ok(response.ok(), await response.text())
    return { payload: response.request().postDataJSON(), positions: (await response.json()).positions }
  }
  const reference = await calibrate(viewer, 'reference', 'F5')
  const locatedReference = reference.positions.find(item => item.reference)
  assert.ok(locatedReference?.found)
  await waitForSpectrumInk(viewer, { id: nextId })
  const readout = viewer.getByLabel('谱图同步读数')
  await readout.filter({ hasText: new RegExp(`坐标：${locatedReference.point + 1}(?!\\d)`) }).waitFor()
  const shifted = reference.positions.find(item => !item.reference && item.point !== null)
  assert.ok(shifted)
  const markerPosition = shifted.point + 1
  await viewer.getByLabel('选择谱线', { exact: true }).selectOption(shifted.id)
  await page.waitForFunction(({ id, position }) =>
    [...document.querySelectorAll('.spectrum-viewer-page [data-marker-key]')].some(marker =>
      marker.dataset.markerKey === id && Math.abs(Number(marker.dataset.markerPosition) - position) < 1e-8),
  { id: shifted.id, position: markerPosition })
  const corrected = await calibrate(viewer, 'all', 'F6')
  assert.deepEqual(corrected.payload.prior_positions, Object.fromEntries(reference.positions
    .filter(item => item.point !== null).map(item => [item.id, item.point])))
  assert.ok(corrected.positions.some(item => item.found))
  checks.push('reference calibration and the next F6 use the same corrected detector points in the spectrum viewer')
  const activeReference = corrected.positions.find(item => item.reference)
  const ordinary = corrected.positions.find(item => item.id === shifted.id)
  const chooseLine = async (id, point) => {
    await viewer.getByLabel('选择谱线', { exact: true }).selectOption(id)
    await readout.filter({ hasText: new RegExp(`坐标：${point + 1}(?!\\d)`) }).waitFor()
  }
  const pressNudge = async (key, point) => {
    await viewer.locator('svg.spectrum-plot').focus()
    await page.keyboard.press(key)
    await readout.filter({ hasText: new RegExp(`坐标：${point + 1}(?!\\d)`) }).waitFor()
  }
  await chooseLine(ordinary.id, ordinary.point)
  await pressNudge('Control+ArrowRight', ordinary.point + 1)
  await chooseLine(activeReference.id, activeReference.point)
  await pressNudge('Control+ArrowRight', activeReference.point + 1)
  await chooseLine(ordinary.id, ordinary.point + 2)
  await viewer.locator(`svg.spectrum-plot [data-marker-key="${ordinary.id}"] circle`).click({ button: 'right' })
  await page.getByRole('menu', { name: '谱线位置菜单', exact: true })
    .getByRole('menuitem', { name: '移向短波', exact: true }).click()
  await readout.filter({ hasText: new RegExp(`坐标：${ordinary.point + 2}(?!\\d)`) }).waitFor()
  await setViewerDisplayMode(viewer, 'single')
  await chooseLine(ordinary.id, ordinary.point + 1)
  await pressNudge('Control+ArrowLeft', ordinary.point)
  await setViewerDisplayMode(viewer, 'multi')
  checks.push('Ctrl+arrow moves the selected CCD point; a one-point reference move propagates to other lines and the marker menu moves it back')

  const selectedBeforeNumbering = await viewer.locator('.spectrum-record-row[aria-selected="true"]').first().locator('td').nth(1).textContent()
  await viewer.getByRole('button', { name: '录入样品编号', exact: true }).click()
  const editor = page.getByRole('dialog', { name: '输入样号', exact: true })
  const sampleGrid = editor.getByRole('region', { name: '样号表格' })
  await sampleGrid.waitFor()
  assert.equal(await sampleGrid.getByRole('columnheader').count(), 11)
  assert.ok(await sampleGrid.locator('tbody tr').count() >= 20)
  assert.ok(await sampleGrid.evaluate(grid => {
    const dialog = grid.closest('dialog')
    const footer = dialog.querySelector('footer').getBoundingClientRect()
    return grid.clientHeight >= 15 * grid.querySelector('tbody tr').offsetHeight
      && grid.getBoundingClientRect().bottom <= footer.top + 1 && footer.bottom <= dialog.getBoundingClientRect().bottom
  }), '显示完整样号网格，确认和退出固定在表格下方')
  await editor.getByRole('button', { name: '样号位置 1', exact: true }).click()
  await editor.getByRole('textbox', { name: '样号输入', exact: true }).fill('验收样号')
  await editor.getByRole('button', { name: '确定', exact: true }).click()
  await editor.waitFor({ state: 'hidden' })
  assert.equal(await recordRows.first().locator('td').nth(2).textContent(), '验收样号')
  assert.equal(await viewer.locator('.spectrum-record-row[aria-selected="true"]').first().locator('td').nth(1).textContent(), selectedBeforeNumbering)
  await viewer.getByRole('button', { name: '清除样品编号', exact: true }).click()
  const clear = page.getByRole('dialog', { name: '清除样品编号', exact: true })
  await clear.getByRole('button', { name: '清除样号', exact: true }).click()
  await clear.waitFor({ state: 'hidden' })
  assert.equal(await recordRows.first().locator('td').nth(2).textContent(), '')
  assert.equal(await viewer.getByRole('button', { name: '锁定谱带记录', exact: true }).isDisabled(), true)
  assert.equal(createHash('sha256').update(await readFile(previous)).digest('hex'), previousSha)
  checks.push('sample numbering and clear update the selected file without moving the selected record or changing the original CDT')

  const downloads = []
  const observeDownload = download => downloads.push(download.suggestedFilename())
  page.on('download', observeDownload)
  const slowCsv = await hold(recordPath(nextId, '/export'))
  await page.getByRole('button', { name: '导出', exact: true }).click()
  await slowCsv.entered
  await recordRows.first().click()
  await waitForSpectrumInk(viewer, { id: firstId })
  const newDownload = page.waitForEvent('download')
  await page.getByRole('button', { name: '导出', exact: true }).click()
  await (await newDownload).delete()
  await slowCsv.finish()
  assert.equal(downloads.length, 1)

  const slowPdf = await hold(recordPath(firstId, '/print-pdf'))
  const oldPrint = await showPrintSettings(page)
  await oldPrint.getByRole('button', { name: '保存谱图 PDF' }).click()
  await slowPdf.entered
  await oldPrint.getByRole('button', { name: '关闭显示与打印' }).click()
  await recordRows.nth(1).click()
  await waitForSpectrumInk(viewer, { id: nextId })
  await slowPdf.finish()
  assert.equal(downloads.length, 1)
  page.off('download', observeDownload)
  checks.push('late record, calibration, CSV and PDF responses cannot take effect after switching records')

  const role = await call(page, '/api/v1/roles', {
    name: 'spectrum-workflow-reader', permission_keys: ['methods.read', 'spectra.read']
  })
  await call(page, '/api/v1/users', {
    username: 'spectrum-reader', password: 'spectrum-test-password', role_ids: [role.id]
  })
  const readContext = await page.context().browser().newContext()
  try {
    const reader = await readContext.newPage()
    reader.setDefaultTimeout(60000)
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
    assert.equal(await reader.getByRole('button', { name: '录入样品编号', exact: true }).isDisabled(), true)
    const write = await reader.evaluate(async () => {
      const group = document.querySelector('.spectrum-viewer-page').dataset.fileGroup
      const headers = { 'Content-Type': 'application/json', Authorization: `Bearer ${sessionStorage.getItem('geospectrum.token')}` }
      const path = `/api/v1/spectra/sample-numbers?group=${encodeURIComponent(group)}`
      const snapshot = await (await fetch(path, { headers })).json()
      return (await fetch(path, { method: 'PUT', headers, body: JSON.stringify({ revision: snapshot.revision, entries: [] }) })).status
    })
    assert.equal(write, 403)
    const print = await showPrintSettings(reader)
    assert.equal(await print.getByRole('button', { name: '保存谱图 PDF' }).isDisabled(), true)
    assert.deepEqual(outputs, [])
  } finally {
    await readContext.close()
  }
  checks.push('real CSV and PDF downloads for the administrator; the read-only role can change view settings without output or legacy-open access')

  const fullTimeFile = path.join(data, 'full-time.cmt')
  await copyFile(path.join(legacy, '测试15-5_20170509_[2-16].cmt'), fullTimeFile)
  const fullTime = await call(page, '/api/v1/legacy-migration/open-file', { purpose: 'spectra', path: fullTimeFile })
  await page.getByRole('button', { name: '刷新', exact: true }).click()
  await selectViewerFile(viewer, `raw:${fullTime.source_sha256}`)
  await waitForSpectrumInk(viewer, { id: `raw:${fullTime.record_ids[0]}` })
  assert.equal(await viewer.locator('.legacy-multi-point-table').count(), 1)
  assert.deepEqual(await toolbarIcons(viewer, '谱线与曝光操作'), lineIcons)
  assert.deepEqual(await toolbarIcons(viewer, '图像查看工具'), imageIcons)
  const exposure = viewer.getByLabel('曝光区间', { exact: true })
  assert.equal(await exposure.isEnabled(), true)
  await exposure.fill('2-3')
  await exposure.press('Enter')
  await viewer.locator('.legacy-spectrum-banner').filter({ hasText: '曝光区间：[2-3]' }).waitFor()
  await setViewerDisplayMode(viewer, 'single')
  assert.equal(await exposure.isEnabled(), true)
  assert.deepEqual(await toolbarIcons(viewer, '图像查看工具'), singleImageIcons)
  checks.push('legacy CMT opens in multi view with working interval input and preserves interval editing in single mode')

  const evaporationFile = path.join(data, 'evaporation.edt')
  await copyFile(path.join(legacy, '20141029_测试.edt'), evaporationFile)
  const evaporationSha = createHash('sha256').update(await readFile(evaporationFile)).digest('hex')
  const evaporationSource = await call(page, '/api/v1/legacy-migration/open-file', { purpose: 'evaporation', path: evaporationFile })
  assert.equal(evaporationSource.source_sha256, evaporationSha)
  await navigate(page, 'analysis-tests', '蒸发曲线', '[data-testid="evaporation-spectrum-page"]')
  const evaporation = page.getByTestId('evaporation-spectrum-page')
  await waitForSpectrumInk(evaporation)
  assert.deepEqual(await toolbarIcons(evaporation, '谱线与曝光操作'), lineIcons)
  assert.deepEqual(await toolbarIcons(evaporation, '图像查看工具'), singleImageIcons)
  assert.equal(await evaporation.getByRole('toolbar', { name: '样品列表操作', exact: true }).count(), 0)
  assert.equal(await evaporation.getByLabel('曝光区间', { exact: true }).isEnabled(), true)
  assert.equal(await evaporation.getByRole('button', { name: /^(开始测量|暂停测量)$/ }).count(), 0)
  assert.equal(await evaporation.getByRole('button', { name: '录入样品编号', exact: true }).isDisabled(), true)
  assert.equal(await evaporation.locator('[data-spectroscopy-icon="reference-correction"]').count(), 1)
  const evaporationReference = await calibrate(evaporation, 'reference', 'F5')
  await waitForSpectrumInk(evaporation)
  const evaporationLines = await calibrate(evaporation, 'all', 'F6')
  assert.ok(evaporationReference.positions.some(item => item.reference))
  assert.ok(evaporationLines.positions.some(item => item.found !== null))
  assert.equal(await evaporation.getByRole('dialog', { name: '参考校正' }).count(), 0)
  assert.equal(createHash('sha256').update(await readFile(evaporationFile)).digest('hex'), evaporationSha)
  checks.push('real legacy EDT enables F5 and F6 and the reference icon no longer opens the manual offset dialog')
}
