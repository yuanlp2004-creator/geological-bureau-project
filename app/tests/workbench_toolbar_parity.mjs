import assert from 'node:assert/strict'
import { copyFile, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { call, navigate } from './contract_browser_support.mjs'
import { assertViewerPlotMenu, openViewerPlotMenu, selectViewerFile, setViewerDisplayMode, waitForSpectrumInk } from './legacy_desk_test_support.mjs'

// FmView.dfm TlbLines and TlbTsImage. FmViewMulti hides pan and print.
// Describe every visible control in order, including controls without an image.
const fields = ['选择谱线', '定位谱线', '曝光区间']
const viewerActions = ['sample-input', 'reference-correction', 'line-correction', 'close']
const sampleActions = [...viewerActions.slice(0, 3), 'measure', 'pause', 'close']
const wdtBar = ['add-line', 'delete-line', ...fields, 'line-correction', 'fit-curve', 'close']
const singleObservation = [
  'previous-band', 'next-band', 'previous-ccd', 'next-ccd', 'select-ccd',
  'crosshair', 'box-zoom', 'pan', 'fit', 'scale-1', 'scale-4', 'scale-10',
  'zoom-x-in', 'zoom-x-out', 'zoom-y-in', 'zoom-y-out', 'reset-y', 'print'
]
const multiObservation = singleObservation.filter(control => control !== 'pan' && control !== 'print')
const source = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../Spec Source/Bin/DATA')

async function checkRow(locator, expected, description) {
  await locator.waitFor({ timeout: 15000 })
  await locator.locator('img[data-spectroscopy-icon]').evaluateAll(images => Promise.all(images.map(image => image.decode())))
  const row = await locator.evaluate(element => [...element.querySelectorAll(
    'button,input,select,textarea,a[href],[role="button"],[role="combobox"]'
  )].filter(control => control.getClientRects().length > 0).map(control => {
    const icon = control.querySelector('img[data-spectroscopy-icon]') ??
      (control.tagName === 'SELECT' ? control.closest('label')?.querySelector('img[data-spectroscopy-icon]') : null)
    const label = control.getAttribute('aria-label') || control.title || control.textContent.trim()
    return { control: icon?.dataset.spectroscopyIcon || label, label, title: control.title, disabled: control.matches(':disabled'),
      icon: icon?.getAttribute('src')?.split('/').pop(), loaded: icon ? icon.complete && icon.naturalWidth > 0 : undefined }
  }))
  assert.deepEqual(row.map(item => item.control), expected, description)
  for (const item of row) {
    if (item.icon) {
      assert.ok(item.loaded, description+'图标未载入 '+item.control)
      assert.equal(item.title, item.label, description+'悬停应只显示功能名称 '+item.control)
    }
  }
  return row
}

export async function checkWorkbenchToolbars(page, fixture, data, output) {
  const result = {}
  await call(page, '/api/v1/methods/current', { method_id: fixture.method_id })
  const groups = {}
  for (const [kind, filename] of [['dispersion', '20141029_测试.wdt'], ['evaporation', '20141029_测试.edt'], ['spectra', '测试15-5_20170509_[2-16].cmt']]) {
    const file = path.join(data, filename)
    await copyFile(path.join(source, filename), file)
    groups[kind] = (await call(page, '/api/v1/legacy-migration/open-file', { purpose: kind, path: file })).source_sha256
  }
  await page.reload()
  await page.getByTestId('workspace').waitFor()
  const quickButtons = page.getByRole('navigation', { name: '常用快捷方式' }).getByRole('button')
  await quickButtons.first().waitFor()
  for (const button of await quickButtons.all()) {
    assert.equal(await button.evaluate(element => element.parentElement.title), await button.getAttribute('aria-label'))
  }
  const analysisMenu = page.locator('[data-navigation-group="analysis-tests"]')
  await analysisMenu.focus()
  await analysisMenu.press('ArrowRight')
  for (const [name, description] of [
    ['色散摄谱', '采集谱图，用于色散校准'],
    ['蒸发摄谱', '逐帧采集谱图，记录蒸发过程'],
    ['样品摄谱', '按样号和重复次数采集样品谱图']
  ]) {
    const entry = page.getByRole('menuitem', { name })
    await entry.waitFor()
    assert.equal(await entry.locator('strong').innerText(), name)
    assert.equal(await entry.locator('small').innerText(), description)
    assert.equal(await entry.getAttribute('title'), description)
  }
  await page.keyboard.press('Escape')

  const captureTasks = []
  const toolbar = { name: '摄谱谱线操作栏', exact: true }
  const visibleToolbars = page.getByRole('toolbar', toolbar)
  async function checkTaskList(host, label) {
    await host.locator('.spectroscopy-task-list').waitFor()
    assert.equal(await visibleToolbars.count(), 0, label+'任务列表不应显示谱线操作栏')
    await host.locator('.spectroscopy-task-list [data-task-id]').first().waitFor()
    await page.getByTestId('spectroscopy-workbench').and(page.locator('[data-switch-locked="false"]')).waitFor()
    assert.equal(await visibleToolbars.count(), 0, label+'任务载入后不应显示谱线操作栏')
  }
  for (const [label, mode] of [['色散摄谱', 'dispersion'], ['蒸发摄谱', 'evaporation'], ['样品摄谱', 'sample']]) {
    const wdt = mode === 'dispersion'
    const task = await call(page, wdt ? '/api/v1/dispersion/tasks' : '/api/v1/acquisitions/tasks', wdt
      ? { name: label, frame_count: 3, dark_frame_count: 1 }
      : { name: label, task_kind: mode, method_id: fixture.method_id, sample_name: 'QA01', burn_frame_count: 3, dark_frame_count: 1 })
    const selector = `[data-testid="${wdt ? 'dispersion' : mode+'-acquisition'}-page"]`
    await navigate(page, 'analysis-tests', label, selector)
    const host = page.locator(selector)
    assert.equal(await page.getByRole('navigation', { name: '摄谱方式' })
      .getByRole('button', { name: label, exact: true }).getAttribute('title'), label)
    const enter = host.locator(`[data-task-id="${task.id}"]`).getByRole('button', { name: '进入摄谱' })
    await enter.waitFor()
    const actions = viewerActions.slice(0, 3)
    // 蒸发摄谱只临时移线。样品摄谱要等有已摄记录才显示移线和保存位置。
    if (mode === 'evaporation') actions.push('谱线左移一点', '谱线右移一点')
    if (mode === 'sample') actions.push('crosshair')
    const expected = wdt ? wdtBar : [...fields, ...actions]
    await checkTaskList(host, label)
    captureTasks.push({label, host, enter, selector})
    await enter.click()
    const desk = host.getByTestId('spectroscopy-console')
    const main = await checkRow(desk.getByRole('toolbar', toolbar), expected, label+'操作')
    if (mode === 'evaporation') {
      assert.deepEqual(main.slice(-2).map(item => item.title),
        ['向短波移动一点（Ctrl+←），仅本次观察有效', '向长波移动一点（Ctrl+→），仅本次观察有效'])
    }
    assert.equal(await desk.locator('.legacy-main-toolbar + .legacy-dock-body').count(), 1, label+'谱线栏应紧接谱图工作区')
    const observation = await checkRow(desk.getByRole('group', { name: '谱图观察工具', exact: true })
      .or(desk.getByRole('toolbar', { name: '图像查看工具' })), singleObservation, label+'观察')
    const input = mode === 'sample' ? await checkRow(desk.locator('.spectroscopy-input-toolbar'),
      ['input-samples','insert-sample','clear-samples'], label+'预录') : []
    if (mode !== 'sample') assert.equal(await desk.locator('.spectroscopy-input-toolbar').count(), 0)
    const excitation = await checkRow(desk.locator('.spectroscopy-controls'), ['capture','preheat','stop','finish'], label+'激发')
    const record = mode === 'sample' ? await checkRow(desk.locator('.capture-record-actions'),
      ['sample-list-input','sample-list-clear','record-lock'], label+'已摄记录') : []
    assert.deepEqual(main.filter(item => !item.disabled).map(item => item.control),
      wdt ? ['close'] : mode === 'sample' ? ['crosshair'] : [], label+'空任务可用操作')
    result[label] = { preparation: [], main, observation, input, excitation, record }
    if (wdt) {
      const bar = desk.getByRole('toolbar', toolbar)
      const opacity = await bar.locator('button:disabled img').evaluateAll(images =>
        images.map(img => Number(getComputedStyle(img).opacity) * Number(getComputedStyle(img.closest('button')).opacity)))
      assert.equal(opacity.length, 4)
      assert.ok(opacity.every(value => value === .4), '色散工具图标仅淡化一次，保持浅灰轮廓')
      await bar.getByRole('button', { name: '关闭窗口', exact: true }).click()
      await checkTaskList(host, label)
      await enter.click()
      await bar.waitFor()
    }
    assert.equal(await desk.getByRole('button', { name: '返回任务列表' }).count(), 0)
    await desk.getByRole('button', { name: '隐藏摄谱窗口' }).click()
    await desk.getByRole('button', { name: '返回任务列表' }).click()
    await checkTaskList(host, label)
  }
  // Go directly from an open console to each other mode. Returning to a
  // previously visited console must expose only that console's toolbar.
  const switches = []
  const modes = page.getByRole('navigation', { name: '摄谱方式' })
  for (const source of captureTasks) {
    for (const target of captureTasks.filter(item => item !== source)) {
      await modes.getByRole('button', {name:source.label, exact:true}).click()
      await checkTaskList(source.host, source.label)
      await source.enter.click()
      const activeBar = source.host.getByRole('toolbar',toolbar)
      await activeBar.waitFor()
      assert.equal(await visibleToolbars.count(), 1)
      await page.getByTestId('spectroscopy-workbench').and(page.locator('[data-switch-locked="false"]')).waitFor()
      await navigate(page,'analysis-tests',target.label,target.selector+' .spectroscopy-task-list')
      await checkTaskList(target.host, target.label)
      await modes.getByRole('button', {name:source.label, exact:true}).click()
      await activeBar.waitFor()
      assert.equal(await visibleToolbars.count(), 1)
      const desk = source.host.getByTestId('spectroscopy-console')
      if (await desk.getByRole('button',{name:'返回任务列表'}).isVisible()) {
        await desk.locator('.legacy-window-caption').click({button:'right'})
        assert.equal(await page.getByRole('menuitem',{name:'返回任务列表'}).count(), 0)
        await page.getByRole('menuitem',{name:'恢复样品表与摄谱窗口'}).click()
      }
      await desk.getByRole('button',{name:'结束',exact:true}).click()
      await checkTaskList(source.host, source.label)
      switches.push([source.label,target.label])
    }
  }
  await writeFile(path.join(output,'capture-switches.json'),JSON.stringify(switches,null,2))

  for (const [label, selector] of [['色散曲线','[data-testid="dispersion-page"][data-view="curve"]'],
    ['蒸发曲线','[data-testid="evaporation-spectrum-page"]'],['谱图查看','[data-testid="spectrum-viewer-page"]'],
    ['样品分析','.analysis-legacy-page']]) {
    await navigate(page, 'analysis-tests', label, selector)
    const host = page.locator(selector)
    if (label === '色散曲线') {
      await selectViewerFile(host, groups.dispersion, true)
      await host.locator('.dispersion-task-list').getByRole('button', { name:'D13-9',exact:true }).click()
    }
    if (label === '蒸发曲线') await selectViewerFile(host, 'raw:'+groups.evaporation)
    if (label === '谱图查看') await selectViewerFile(host, 'raw:'+groups.spectra)
    await waitForSpectrumInk(host)
    if (label === '蒸发曲线') {
      const menu = await openViewerPlotMenu(host)
      await assertViewerPlotMenu(menu, true)
      const toggle = menu.getByRole('menuitemcheckbox', { name: '显示分时', exact: true })
      await toggle.waitFor()
      if (await toggle.getAttribute('aria-checked') === 'true') {
        await toggle.click()
        await openViewerPlotMenu(host)
      }
      await toggle.click()
      await host.getByRole('complementary', { name: '分时数据' }).getByText('第1次积分强度', { exact: true }).waitFor()
    }
    if (label === '谱图查看') {
      const menu = await openViewerPlotMenu(host)
      await assertViewerPlotMenu(menu)
      assert.equal(await menu.getByRole('menuitem', { name: '上一 CCD' }).isDisabled(), true)
      const fixed = menu.getByRole('menuitemcheckbox', { name: '固定视图' })
      assert.equal(await fixed.getAttribute('aria-checked'), 'true')
      await fixed.click()
      await openViewerPlotMenu(host)
      assert.equal(await fixed.getAttribute('aria-checked'), 'false')
      await fixed.click()
      // The same canvas still contains the multi-sample plot when the grayscale strip first appears.
      const multiPaint = await waitForSpectrumInk(host)
      await setViewerDisplayMode(host, 'single')
      await waitForSpectrumInk(host, { after: multiPaint.seq })
      await assertViewerPlotMenu(await openViewerPlotMenu(host), true)
      await menu.getByRole('menuitemcheckbox', { name: '显示分时' }).click()
      const panel = host.getByRole('complementary', { name: '分时数据' })
      await panel.getByText('第1次积分强度', { exact: true }).waitFor()
      await panel.getByText('第1次空白强度', { exact: true }).waitFor()
      const singlePaint = await waitForSpectrumInk(host)
      await setViewerDisplayMode(host, 'multi')
      await waitForSpectrumInk(host, { after: singlePaint.seq })
      await assertViewerPlotMenu(await openViewerPlotMenu(host))
      assert.equal(await host.locator('.spectrum-point-panel').count(), 0)
      await page.keyboard.press('Escape')
    }
    const expected = label === '色散曲线' ? wdtBar : label === '样品分析' ?
      ['选择分析谱线','定位分析谱线','曝光区间', ...sampleActions] : [...fields, ...viewerActions]
    const main = await checkRow(host.locator('.legacy-view-top'), expected, label+'操作')
    const observation = await checkRow(host.getByRole('toolbar', { name:'图像查看工具' }),
      label === '谱图查看' ? multiObservation : singleObservation, label+'观察')
    const multi = label === '谱图查看'
    const analysis = label === '样品分析'
    const record = multi || analysis ? await checkRow(host.locator('.legacy-record-toolbar'),
      ['sample-list-input', 'sample-list-clear', ...(multi ? ['multi-view'] : []), 'record-lock'], label+'记录') : []
    if (multi || label === '蒸发曲线') {
      assert.deepEqual(main.filter(item => item.disabled).map(item => item.control),
        multi ? [] : ['sample-input'], label+'旧文件可用操作')
    }
    result[label] = { main, observation, record }
  }
  // Reproduce the original false pass on an offscreen copy. A plain SVG
  // button with no legacy icon metadata must still be reported as an extra.
  const probe = await page.locator('.analysis-legacy-page .legacy-view-top').evaluateHandle(toolbar => {
    const clone = toolbar.cloneNode(true)
    clone.dataset.testid = 'unexpected-control-probe'
    Object.assign(clone.style, {position:'fixed', left:'-10000px'})
    const extra = document.createElement('button')
    extra.setAttribute('aria-label','额外的手填偏移')
    extra.append(document.createElementNS('http://www.w3.org/2000/svg','svg'))
    clone.append(extra)
    toolbar.parentNode.append(clone)
    return clone
  })
  try {
    await assert.rejects(checkRow(page.getByTestId('unexpected-control-probe'),
      result['样品分析'].main.map(item => item.control), '额外按钮'), error =>
      error.code === 'ERR_ASSERTION' && error.actual?.includes('额外的手填偏移'))
  } finally {
    await probe.evaluate(clone => clone.remove())
    await probe.dispose()
  }
  await navigate(page, 'analysis-tests', '谱图查看', '[data-testid="spectrum-viewer-page"]')
  const viewer = page.getByTestId('spectrum-viewer-page')
  await selectViewerFile(viewer, 'raw:'+groups.dispersion)
  await waitForSpectrumInk(viewer)
  const viewerBar = viewer.getByRole('toolbar', { name: '谱线与曝光操作' })
  const wdtViewerRow = await checkRow(viewerBar, [...fields, ...viewerActions], '谱图查看打开旧 WDT')
  assert.deepEqual(wdtViewerRow.filter(item => item.icon && item.disabled).map(item => item.control),
    ['sample-input', 'reference-correction'])
  assert.equal(await viewerBar.getByRole('button', { name: '校正谱线', exact: true }).getAttribute('aria-keyshortcuts'), 'F6')
  result['谱图查看 WDT'] = wdtViewerRow
  await writeFile(path.join(output,'toolbar-parity.json'), JSON.stringify(result,null,2))
}
