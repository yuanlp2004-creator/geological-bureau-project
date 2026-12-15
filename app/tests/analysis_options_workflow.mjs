import assert from 'node:assert/strict'
import { calibrateOperatorDesk, call, navigate } from './contract_browser_support.mjs'
import { waitForSpectrumInk } from './legacy_desk_test_support.mjs'

export async function checkAnalysisOptions(page, checks, fixture) {
  const optionsPath = '/api/v1/analyses/options'
  await call(page, '/api/v1/methods/current', { method_id: fixture.method_id })
  await page.reload()
  await page.getByTestId('workspace').waitFor()
  const options = await call(page, optionsPath)
  const source = options.samples.find(item => item.id === fixture.sample_id)
  assert.ok(source)
  await call(page, '/api/v1/analyses/intensity-output/defaults', {
    save_intensity: false, print_intensity: false, print_to_text: true, save_positions: false,
  }, 'PUT')
  const optionsUrl = url => url.pathname === optionsPath
  let requests = 0
  let holdNext = null
  let releaseHeld
  function holdOptions() {
    holdNext = new Promise(resolve => { releaseHeld = resolve })
    return page.waitForRequest(request => optionsUrl(new URL(request.url())))
  }
  const routeOptions = async route => {
    requests++
    const held = holdNext
    holdNext = null
    if (held) {
      await held
      await route.fulfill({ status: 422, json: { detail: '第一次读取候选失败' } })
    } else {
      await route.continue()
    }
  }
  const goAnalysis = () => navigate(page, 'analysis-tests', '样品分析', '.analysis-page')
  const host = page.locator('.analysis-page')
  const plot = host.locator('.analysis-desk-spectrum')
  const setup = page.getByRole('dialog', { name: '选择谱图', exact: true })
  const form = setup.locator('form.analysis-spectrum-picker')
  async function action(name) {
    await waitForSpectrumInk(plot)
    await plot.locator('svg.spectrum-plot > .plot-background').click({ button: 'right', position: { x: 10, y: 35 } })
    await page.getByRole('menu', { name: '谱图菜单', exact: true }).getByRole('menuitem', { name: '分析操作', exact: true }).click()
    await page.getByRole('menuitem', { name, exact: true }).click()
  }
  const openPicker = () => host.getByRole('button', { name: '选择谱图', exact: true }).click()

  async function checkReport(runId) {
    const print = page.getByRole('dialog', { name: '打印报告', exact: true })
    const close = () => print.getByRole('button', { name: '取消' }).click()
    const before = await call(page, '/api/v1/reports')
    const detail = () => call(page, `/api/v1/analyses/runs/${runId}`)
    const initial = await detail()
    const next = host.getByRole('button', { name: '下一谱线', exact: true })
    const mergeUrl = '**/api/v1/analyses/runs/' + runId + '/results/merge'
    await page.route(mergeUrl, route => route.fulfill({ status: 409, json: {
      detail: { code: 'analysis_merge_qc_stale', message: '请复核本次合并' }
    } }), { times: 1 })
    await next.click()
    await page.getByText(/请复核本次合并/).first().waitFor()
    assert.equal(await print.count(), 0)
    assert.equal((await detail()).curves.merges.length, initial.curves.merges.length)
    await next.click()
    await print.waitFor()
    assert.equal(await host.locator('.analysis-inline-review').count(), 0)
    assert.ok(await print.getByRole('checkbox', { name: '打印报告', exact: true }).isChecked())
    assert.ok(await print.getByLabel('保存报告', { exact: true }).isChecked())
    assert.match(await print.getByLabel('报告编号').inputValue(), /_\d{8}_\d{4}$/)
    const merged = await detail()
    assert.equal(merged.curves.merges.length, initial.curves.merges.length + 1)
    const saved = merged.curves.merges.at(-1)
    assert.ok(saved.results.length > 0)
    await close()
    assert.equal((await call(page, '/api/v1/reports')).length, before.length)
    await action('合并记录')
    const history = page.getByRole('dialog', { name: '合并记录' })
    assert.ok((await history.getByRole('table').innerText()).includes(saved.results[0].sample_name))
    await history.getByRole('button', { name: '关闭合并记录' }).click()
    await action('打印报告')
    await print.getByRole('checkbox', { name: '打印报告', exact: true }).uncheck()
    const number = 'QA-ANALYSIS-REPORT'
    await print.getByLabel('报告编号').fill(number)
    await print.getByRole('button', { name: '确定', exact: true }).click()
    const preview = page.getByRole('dialog', { name: /QA-ANALYSIS-REPORT.*报告预览/ })
    await preview.waitFor()
    await preview.frameLocator('iframe').locator('tbody tr').first().waitFor()
    const layout = await preview.evaluate(dialog => {
      const frame = dialog.querySelector('iframe')
      const last = frame.contentDocument.body.lastElementChild.getBoundingClientRect()
      return { width: dialog.offsetWidth, gap: frame.clientHeight - last.bottom, overflow: dialog.scrollWidth - dialog.clientWidth }
    })
    assert.ok(layout.width < 800 && layout.gap >= -1 && layout.gap < 40 && layout.overflow <= 1,
      `短报告应随内容收紧且末行完整可见 ${JSON.stringify(layout)}`)
    const downloading = page.waitForEvent('download')
    await preview.getByRole('button', { name: '确认并保存', exact: true }).click()
    const download = await downloading
    assert.equal(await download.failure(), null)
    const { readFile } = await import('node:fs/promises')
    assert.equal((await readFile(await download.path())).subarray(0, 5).toString(), '%PDF-')
    await preview.waitFor({ state: 'hidden' })
    const report = (await call(page, '/api/v1/reports')).find(row => row.report_number === number)
    assert.ok(['confirmed', 'published'].includes(report.status))
    assert.deepEqual(report.source_run_ids, [runId])
    const model = (await call(page, '/api/v1/reports/' + report.id)).model
    assert.equal(model.runs[0].merge_snapshot_id, saved.id)
    assert.equal(model.runs[0].qc_snapshot_id, merged.quality.latest_snapshot.id)
    assert.equal((await detail()).curves.merges.length, merged.curves.merges.length)
    checks.push('合并失败保留曲线，完成直达打印报告，取消不写报告，合并历史可查，确认保存 PDF 引用同一质控与合并版本')
  }

  await page.route(optionsUrl, routeOptions)
  try {
    await goAnalysis()
    const batch = host.getByLabel('选择分析批次')
    await batch.locator(`option[value="${fixture.grouped_run_id}"]`).waitFor({ state: 'attached' })
    if (await batch.inputValue() !== String(fixture.grouped_run_id)) await batch.selectOption(String(fixture.grouped_run_id))
    const rows = host.locator('.analysis-sample-rail tbody tr')
    await page.waitForFunction(() => [...document.querySelectorAll('.analysis-sample-rail tbody tr')]
      .map(row => row.lastElementChild?.textContent).join(',') === '1,1,2,2')
    assert.deepEqual(await rows.evaluateAll(items => items.map(row => row.dataset.sampleRole)),
      ['control', 'control', 'standard', 'standard'])
    assert.equal(requests, 0, 'the second task is correctly grouped and classified before opening any of its spectra')
    checks.push('真实双任务同名重复草稿在首屏显示 1、1、2、2，管理样和标准样角色正确，未读取候选')
    await plot.locator('svg.spectrum-plot > .plot-background').click({ button: 'right', position: { x: 10, y: 35 } })
    await page.getByRole('menuitem', { name: '分析操作', exact: true }).click()
    await page.getByRole('menuitem', { name: '校线结果' }).waitFor()
    assert.equal(await page.getByRole('menuitem', { name: '曲线与分析结果' }).count(), 0)
    await page.keyboard.press('Escape')
    await batch.selectOption(String(fixture.run_id))
    await waitForSpectrumInk(plot)
    assert.equal(await host.getByLabel('选择分析批次').inputValue(), String(fixture.run_id))
    await plot.locator('svg.spectrum-plot > .plot-background').click({ position: { x: 180, y: 90 } })
    const pointPath = url => url.pathname.endsWith('/point-details') && !url.searchParams.has('all_points')
    const failPoint = route => route.fulfill({ status: 422, json: { detail: '分时读取失败' } })
    await page.route(pointPath, failPoint)
    await action('点位明细')
    const details = page.getByRole('dialog', { name: '谱图点位明细', exact: true })
    const retryPoint = details.getByRole('button', { name: '重试', exact: true })
    await retryPoint.waitFor()
    await page.unroute(pointPath, failPoint)
    await retryPoint.click()
    await details.locator('tbody tr').first().waitFor()
    await details.getByRole('button', { name: '关闭谱图点位明细', exact: true }).click()
    checks.push('点位明细直接读取，首次请求失败后重试加载分时数据')
    await action('曲线与分析结果')
    await host.getByRole('heading', { name: '标准曲线', exact: true }).waitFor()
    await host.getByRole('tab', { name: '标准点修正' }).click()
    await host.getByText('暂无管理样', { exact: true }).waitFor()
    assert.equal(await host.getByLabel(/给定含量/).count(), 0)
    assert.ok(await host.getByLabel('修正强度').first().isEnabled())
    await host.getByLabel('修正强度').nth(1).focus()
    assert.equal(await host.getByLabel('曲线标准点').inputValue(), '1')
    assert.equal(await host.locator('.curve-correction .analysis-point-active input').first().isDisabled(), true)
    assert.equal(await host.locator('.standard-curve-toolbar').getByText('强度还原', { exact: true }).count(), 0)
    await host.getByRole('tab', { name: '标准列表' }).click()
    assert.equal(requests, 0, 'opening existing analysis and curves does not read candidates')
    assert.equal(await host.getByRole('dialog', { name: '数据检查' }).count(), 0)
    assert.equal(await host.locator('.analysis-review-qc,.analysis-sidebar').count(), 0)
    await checkReport(fixture.run_id)
    assert.equal(await plot.count(), 1, 'closing the results must leave just one interactive spectrum desk')
    checks.push('已有分析批次、谱图和标准曲线正常显示，全程无分析候选请求')

    const groupedDetailsUrl = '**/api/v1/analyses/runs/' + fixture.grouped_run_id
    let releaseDetails
    const detailsGate = new Promise(resolve => { releaseDetails = resolve })
    const holdDetails = async route => {
      await detailsGate
      await route.continue()
    }
    await page.route(groupedDetailsUrl, holdDetails)
    try {
      const started = page.waitForRequest(groupedDetailsUrl)
      await batch.selectOption(String(fixture.grouped_run_id))
      await started
      await host.getByRole('button', { name: '关闭样品分析', exact: true }).click()
      assert.equal(await batch.inputValue(), '')
      assert.equal(await host.getByRole('button', { name: '关闭样品分析', exact: true }).isDisabled(), true)
      const reply = page.waitForResponse(groupedDetailsUrl)
      releaseDetails()
      await (await reply).finished()
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
      assert.equal(await batch.inputValue(), '', 'late detail cannot reopen a closed analysis run')
    } finally {
      releaseDetails()
      await page.unroute(groupedDetailsUrl, holdDetails)
    }
    await batch.selectOption(String(fixture.run_id))
    await waitForSpectrumInk(plot)
    checks.push('closing a batch discards its late response and leaves another batch selectable')

    const firstRequest = holdOptions()
    await action('选择谱图')
    await firstRequest
    await setup.getByRole('status').filter({ hasText: '正在读取分析选项' }).waitFor()
    assert.equal(requests, 1, 'opening the disclosed form joins the pending setup request')
    releaseHeld()
    const error = setup.getByRole('alert').filter({ hasText: '第一次读取候选失败' })
    await error.getByRole('button', { name: '重新读取分析选项' }).click()
    assert.equal(await host.getByRole('dialog', { name: '分析设置' }).count(), 0)
    assert.equal(await setup.locator('.analysis-run-list').count(), 0)
    await form.getByLabel('批次名称').fill('候选按需读取验证')
    const task = form.locator('.analysis-task-check').filter({ hasText: '管理重复组' })
    await task.locator('input').check()
    assert.equal(await form.locator('.analysis-sample-check input:checked').count(), 2)
    await form.getByRole('button', { name: '清空选择' }).click()
    const row = form.locator('.analysis-picker-row').filter({has: page.locator(`[data-sample-id="${source.id}"]`)})
    const single = options.samples.filter(item => item.acquisition_task_id === source.acquisition_task_id).length === 1
    const sample = single ? row.locator('.analysis-task-check') : row.locator(`.analysis-sample-check[data-sample-id="${source.id}"]`)
    if (single) {
      assert.equal(await row.getByRole('checkbox').count(), 1)
      assert.equal(await row.locator('.analysis-picker-repeats').innerText(), String(source.repeat_index + 1))
    }
    await sample.locator('input').check()
    await form.getByLabel('计算模式').selectOption('legacy_2_0_2')
    await form.getByRole('checkbox', { name: /逐谱线慢进/ }).uncheck()
    assert.equal(requests, 2)

    await setup.getByRole('button', { name: '关闭选择谱图' }).click()
    await openPicker()
    assert.equal(await form.getByLabel('批次名称').inputValue(), '候选按需读取验证')
    assert.ok(await sample.locator('input').isChecked())
    const createdResponse = page.waitForResponse(item => item.url().endsWith('/api/v1/analyses/runs') && item.request().method() === 'POST')
    await form.getByRole('button', { name: '打开谱图' }).click()
    const response = await createdResponse
    assert.equal(response.status(), 201, await response.text())
    const created = await response.json()
    assert.equal(created.samples[0].acquisition_sample_id, source.id)
    assert.equal(created.slow_mode, false)
    await setup.waitFor({ state: 'hidden' })
    await waitForSpectrumInk(plot)
    assert.equal(requests, 3, 'reopening setup refreshes candidates without replacing the draft')
    checks.push('选谱按需读取、失败可重试，整组选择重复记录，重开保留草稿并用实际接口创建批次')

    await page.reload()
    await page.getByTestId('workspace').waitFor()
    await goAnalysis()
    await batch.locator(`option[value="${created.id}"]`).waitFor({ state: 'attached' })
    await host.getByRole('button', { name: '开始测量', exact: true }).waitFor()
    if (await batch.inputValue() !== String(created.id)) await batch.selectOption(String(created.id))
    assert.equal(requests, 3, 'opening a previously created draft does not load options')
    await calibrateOperatorDesk(page, host)
    await action('校线结果')
    const calibration = page.getByRole('dialog', { name: '校正谱线', exact: true })
    const list = calibration.getByRole('region', { name: '校线结果列表' })
    await list.locator('tbody tr').first().waitFor()
    // Stress the real layout without changing calibration data for the subsequent measurement.
    const layout = await list.evaluate(region => {
      const dialog = region.closest('dialog')
      const tbody = region.querySelector('tbody')
      const original = tbody.rows.length
      try {
        while (tbody.rows.length < 300) tbody.append(tbody.rows[0].cloneNode(true))
        const controls = [...dialog.querySelectorAll('header, select, thead, .viewer-dialog-actions button')]
        const positions = () => controls.map(control => control.getBoundingClientRect().top)
        const bounds = dialog.getBoundingClientRect()
        const top = positions()
        region.scrollTop = region.scrollHeight
        const last = tbody.lastElementChild.getBoundingClientRect()
        const table = region.getBoundingClientRect()
        return {
          scrolled: region.scrollTop > 0 && dialog.scrollHeight <= dialog.clientHeight + 1,
          pinned: positions().every((y, i) => Math.abs(y - top[i]) <= 1),
          visible: controls.every(control => {
            const rect = control.getBoundingClientRect()
            return rect.top >= bounds.top && rect.bottom <= bounds.bottom
          }),
          lastRow: last.top >= table.top && last.bottom <= table.bottom + 1
        }
      } finally {
        while (tbody.rows.length > original) tbody.lastElementChild.remove()
        region.scrollTop = 0
      }
    })
    assert.deepEqual(layout, { scrolled: true, pinned: true, visible: true, lastRow: true })
    await calibration.getByRole('button', { name: '保存位置为方法草稿', exact: true }).waitFor()
    await calibration.getByRole('button', { name: '关闭', exact: true }).click()
    checks.push('校线结果扩至 300 行时仅表格滚动，表头、位置来源和底部按钮不移动，末行完整可见')
    await host.getByRole('button', { name: '开始测量', exact: true }).click()
    const calculation = page.getByRole('dialog', { name: '分析计算', exact: true })
    await calculation.waitFor()
    assert.equal(requests, 4, 'measurement loads the preferences and output defaults when needed')
    assert.equal(await calculation.getByRole('checkbox', { name: '保存强度', exact: true }).isChecked(), false)
    const printToText = calculation.getByRole('checkbox', { name: '打印到文本', exact: true })
    assert.equal(await printToText.isChecked(), true)
    await printToText.uncheck()
    await calculation.getByRole('button', { name: '确定', exact: true }).click()
    await host.getByRole('heading', { name: '标准曲线', exact: true }).waitFor()
    assert.equal((await call(page, `/api/v1/analyses/runs/${created.id}`)).status, 'completed')
    checks.push('已有草稿独立打开，测量按需读取设置，分析计算显示保存的默认值并确认进入标准曲线')

    await host.locator('.analysis-inline-review-header').getByRole('button', { name: '关闭', exact: true }).click()
    const leavingRequest = holdOptions()
    await openPicker()
    await leavingRequest
    await form.getByLabel('批次名称').fill('跨页保留')
    await sample.locator('input').check()
    assert.equal(requests, 5)
    // Change the workbench route while the settings dialog owns focus.
    await page.locator('[data-navigation-group="workspace"]').evaluate(button => button.click())
    await host.waitFor({ state: 'hidden' })
    const trigger = page.locator('[data-navigation-group="analysis-tests"]')
    await trigger.focus()
    await trigger.press('ArrowRight')
    await page.getByRole('menuitem', { name: '样品分析' }).click()
    await setup.waitFor()
    await form.getByLabel('批次名称').waitFor()
    assert.equal(await form.getByLabel('批次名称').inputValue(), '跨页保留')
    assert.ok(await sample.locator('input').isChecked())
    assert.equal(requests, 6, 'restored settings need their own candidates')
    const obsoleteResponse = page.waitForResponse(item => optionsUrl(new URL(item.url())) && item.status() === 422)
    releaseHeld()
    await obsoleteResponse
    assert.equal(await setup.getByRole('alert').count(), 0)
    assert.equal(await form.getByLabel('批次名称').isVisible(), true)
    await setup.getByRole('button', { name: '关闭选择谱图' }).click()
    checks.push('离开再返回可恢复选谱内容，前次访问迟到的候选失败不覆盖当前状态')

    const capabilitiesUrl = '**/api/v1/capabilities'
    const runsUrl = '**/api/v1/analyses/runs'
    const capabilities = await call(page, '/api/v1/capabilities')
    const analysisEntry = capabilities.capabilities.flatMap(item => item.navigation_entries).find(item => item.page === 'analysis')
    analysisEntry.view = 'curve'
    const navigateDirectlyToCurve = route => route.fulfill({ json: capabilities })
    const showEmptyRuns = route => route.fulfill({ json: [] })
    await page.route(capabilitiesUrl, navigateDirectlyToCurve)
    await page.route(runsUrl, showEmptyRuns)
    try {
      await page.reload()
      await page.getByTestId('workspace').waitFor()
      await goAnalysis()
      await form.getByLabel('批次名称').waitFor()
      assert.equal(requests, 7, 'the expanded form in an empty review asks for its candidates')
      checks.push('批次为空并直接进入复核时，直接显示选择谱图窗口')
    } finally {
      await page.unroute(capabilitiesUrl, navigateDirectlyToCurve)
      await page.unroute(runsUrl, showEmptyRuns)
    }

    const failRuns = route => route.fulfill({ status: 409, json: { detail: {
      code: 'analysis_snapshot_band_mismatch', message: '历史分析谱带与原始采集记录不一致'
    } } })
    await page.route(runsUrl, failRuns)
    try {
      await page.reload()
      await page.getByTestId('workspace').waitFor()
      await goAnalysis()
      await host.getByRole('button', { name: '重新读取分析批次' }).waitFor()
      await plot.click({ button: 'right' })
      await page.getByRole('menuitem', { name: '选择谱图', exact: true }).click()
      await setup.getByText(/无法读取分析批次/).waitFor()
      assert.equal(await setup.getByText(/正在读取分析选项/).count(), 0)
    } finally {
      await page.unroute(runsUrl, failRuns)
    }
    await setup.getByRole('button', { name: '重新读取分析批次' }).click()
    await batch.locator(`option[value="${created.id}"]`).waitFor({ state: 'attached' })
    await form.getByLabel('批次名称').waitFor()
    checks.push('批次读取失败时选谱窗口可重试，恢复批次和选谱表单')
  } finally {
    releaseHeld?.()
    await page.unroute(optionsUrl, routeOptions)
  }
}
