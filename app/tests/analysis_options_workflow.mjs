import assert from 'node:assert/strict'
import path from 'node:path'
import { calibrateOperatorDesk, call, navigate } from './contract_browser_support.mjs'
import { waitForSpectrumInk } from './legacy_desk_test_support.mjs'

export async function checkAnalysisOptions(page, checks, fixture, output) {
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
  const showResults = host.getByRole('button', { name: '显示结果', exact: true })
  const closeReview = () => host.locator('.analysis-inline-review-header').getByRole('button', { name: '关闭', exact: true }).click()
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

    for (let index = 0; index < 50; index++) {
      await call(page, '/api/v1/reports', { analysis_run_ids: [runId], report_number: '其他预览' })
    }
    assert.ok(!(await call(page, '/api/v1/reports')).some(row => row.id === report.id))
    await action('打印报告')
    await print.getByLabel('报告编号').fill(number)
    const reopened = page.waitForResponse(r => r.url().endsWith('/reports/' + report.id + '/preview'))
    await print.getByRole('button', { name: '确定', exact: true }).click()
    assert.equal((await reopened).status(), 200)
    await preview.getByRole('button', { name: '关闭', exact: true }).click()
    assert.deepEqual((await call(page, '/api/v1/reports?report_number=' + number)).map(row => row.id), [report.id])
    checks.push('同批合并记录被 50 份草稿挤出首屏后，可复用已确认报告且不新增版本')
  }

  async function checkNeighbor() {
    const { run_id: id, copper } = fixture.neighbor
    const base = '/api/v1/analyses/runs/' + id
    await goAnalysis()
    await host.getByLabel('选择分析批次').selectOption(String(id))
    const select = host.getByLabel('选择分析谱线', { exact: true })
    const marker = plot.locator(`[data-marker-key="${copper}"]`)
    await select.selectOption(copper)
    await marker.waitFor()
    const start = host.getByRole('button', { name: '开始测量', exact: true })
    const dialog = page.getByRole('dialog', { name: '校正谱线', exact: true })
    const calibrate = async key => {
      const reply = page.waitForResponse(r => new URL(r.url()).pathname === base + '/spectra/0/calibration/preview')
      await select.press(key)
      const response = await reply
      assert.ok(response.ok(), await response.text())
      await host.getByRole('button', { name: '校正谱线', exact: true }).waitFor()
      return response.json()
    }
    const move = async () => {
      await calibrate('F5')
      await page.waitForFunction(() => document.querySelector('[aria-keyshortcuts="F6"]:not(:disabled)') !== null)
      for (let i = 0; i < 20; i++) await select.press('Control+ArrowRight')
      assert.equal(Number(await marker.getAttribute('data-marker-position')), 921)
    }
    const confirm = async () => {
      const result = await calibrate('F6')
      const row = result.positions.find(item => item.line_id === copper)
      assert.ok(row.confirmation_required && !result.measurement_ready && row.measured_point === 920)
      await action('校线结果')
      assert.ok(await start.isDisabled())
      await dialog.getByRole('button', { name: '确认第 921 点' }).click()
      await dialog.getByText(/已确认/).waitFor()
      await dialog.getByRole('button', { name: '关闭', exact: true }).click()
      assert.ok(await start.isEnabled())
    }
    const restore = async () => {
      await marker.locator('circle').first().click({ button: 'right' })
      await page.getByRole('menuitem', { name: '还原全部位置', exact: true }).click()
      await waitForSpectrumInk(plot)
      assert.ok(await start.isDisabled())
      assert.equal(Math.round(Number(await marker.getAttribute('data-marker-position'))), 901)
    }
    await move()
    await confirm()
    await confirm()
    await restore()
    await calibrateOperatorDesk(page, host)
    await action('校线结果')
    const copperRow = dialog.locator('tbody tr').filter({ hasText: 'Cu' })
    await copperRow.getByText('校线点 903', { exact: true }).waitFor()
    const save = page.waitForResponse(r => new URL(r.url()).pathname === base + '/spectra/0/calibration'
      && r.request().method() === 'POST')
    await dialog.getByRole('button', { name: '保存位置为方法草稿' }).click()
    const saved = await save
    assert.ok(saved.ok(), await saved.text())
    assert.equal(saved.request().postDataJSON().manual_points[copper], 902)
    const draft = await saved.json()
    const readback = await call(page, '/api/v1/methods/' + draft.id + '/lines')
    const wave = readback.lines.find(line => line.id === copper).actual_wavelength_nm
    assert.equal(await copperRow.locator('td').nth(-4).textContent(), wave.toFixed(5))
    assert.equal(draft.published_version.id, fixture.neighbor.version_id)
    await dialog.getByRole('button', { name: '关闭', exact: true }).click()
    checks.push('还原全部后重新校线，显示与提交均为第 903 点，回读方法草稿的波长一致，发布版本未变')
    await restore()
    await move()
    await confirm()
    if (output) await page.screenshot({ path: path.join(output, 'analysis-confirmed-neighbor.png') })
    const request = page.waitForResponse(r => new URL(r.url()).pathname === base + '/start')
    await start.click()
    const response = await request
    assert.ok(response.ok(), await response.text())
    const receipt = (await response.json()).measurement_calibration
    assert.equal(receipt.manual_points[copper], 920)
    assert.equal(receipt.positions[copper].measured_point, 920)
    await page.getByRole('dialog', { name: '分析计算', exact: true }).waitFor()
    const final = await call(page, base)
    assert.equal(final.line_results.find(row => row.line_id === copper).peak_position, 920)
    checks.push('真实校线接口与双峰谱，手调 Cu 跨 Mn 到第 921 点，重复 F6 及还原均撤销确认，再确认后 F9 和积分同点')
    await page.reload()
    await page.getByTestId('workspace').waitFor()
  }
  await checkNeighbor()
  await page.route(optionsUrl, routeOptions)
  try {
    await goAnalysis()
    const batch = host.getByLabel('选择分析批次')
    await batch.locator(`option[value="${fixture.grouped_run_id}"]`).waitFor({ state: 'attached' })
    if (await batch.inputValue() !== String(fixture.grouped_run_id)) await batch.selectOption(String(fixture.grouped_run_id))
    const rows = host.locator('.analysis-sample-rail tbody tr[aria-selected]')
    await rows.nth(3).getByTitle(/样品序号 2/).waitFor()
    assert.deepEqual(await rows.locator('button[title*="样品序号 "]').evaluateAll(buttons =>
      buttons.map(button => button.title.match(/样品序号 (\d+)/)?.[1])), ['1', '1', '2', '2'])
    assert.deepEqual(await rows.evaluateAll(items => items.map(row => row.dataset.sampleRole)),
      ['control', 'control', 'standard', 'standard'])
    assert.equal(requests, 0, 'the second task is correctly grouped and classified before opening any of its spectra')
    checks.push('真实双任务同名重复草稿的样号悬停显示序号 1、1、2、2，管理样和标准样角色正确，未读取候选')
    await plot.locator('svg.spectrum-plot > .plot-background').click({ button: 'right', position: { x: 10, y: 35 } })
    await page.getByRole('menuitem', { name: '分析操作', exact: true }).click()
    await page.getByRole('menuitem', { name: '校线结果' }).waitFor()
    assert.equal(await page.getByRole('menuitem', { name: '曲线与分析结果' }).count(), 0)
    await page.keyboard.press('Escape')
    await calibrateOperatorDesk(page, host)
    await action('校线结果')
    const groupedCalibration = page.getByRole('dialog', { name: '校正谱线', exact: true })
    const lookup = groupedCalibration.getByLabel('测量点位核对')
    await groupedCalibration.getByText('校线点 903', { exact: true }).waitFor()
    await lookup.selectOption('1')
    await groupedCalibration.getByText('摄谱保存点 902', { exact: true }).waitFor()
    assert.ok(await groupedCalibration.getByRole('button', { name: '保存位置为方法草稿' }).isDisabled())
    await groupedCalibration.getByRole('button', { name: '关闭', exact: true }).click()
    checks.push('同批第一条显示校线点 903，第二条显示其摄谱保存点 902，核对他样时不可写入方法')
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
    await showResults.click()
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
    assert.equal(await form.getByRole('checkbox', { name: /逐谱线慢进/ }).count(), 0)
    assert.equal(await form.getByLabel('慢进超时（秒）').count(), 0)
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
    await host.getByText('请先校参考线（F5）', { exact: true }).waitFor()
    assert.equal(await showResults.count(), 0)
    const runPath = '/api/v1/analyses/runs/' + created.id
    const lineSelect = host.getByLabel('选择分析谱线', { exact: true })
    const marker = id => plot.locator(`[data-marker-key="${id}"]`)
    const position = async id => Number(await marker(id).getAttribute('data-marker-position'))
    const correct = async (scope, key) => {
      const reply = page.waitForResponse(response => {
        const url = new URL(response.url())
        return url.pathname === runPath + '/spectra/0/calibration/preview' && url.searchParams.get('scope') === scope
      })
      await lineSelect.press(key)
      const result = await reply
      assert.ok(result.ok(), await result.text())
      return { centers: result.request().postDataJSON().search_points, preview: await result.json() }
    }
    await lineSelect.selectOption(fixture.line_id)
    const initialCopper = Math.round(await position(fixture.line_id) - 1)
    await lineSelect.press('Control+ArrowRight')
    const beforeF5 = await correct('all', 'F6')
    assert.equal(beforeF5.centers[fixture.line_id], initialCopper + 1)
    assert.ok(await host.getByRole('button', { name: '开始测量', exact: true }).isDisabled())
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
    await marker(fixture.line_id).locator('circle').first().click({ button: 'right' })
    await page.getByRole('menuitem', { name: '还原全部位置', exact: true }).click()
    await waitForSpectrumInk(plot)
    assert.equal(Math.round(await position(fixture.line_id) - 1), initialCopper)
    assert.ok(await host.getByRole('button', { name: '开始测量', exact: true }).isDisabled())
    await plot.locator('svg.spectrum-plot > .plot-background').click({ button: 'right', position: { x: 10, y: 35 } })
    await page.getByRole('menuitem', { name: '分析操作', exact: true }).click()
    assert.ok(await page.getByRole('menuitem', { name: '校线结果', exact: true }).isDisabled())
    await page.keyboard.press('Escape')
    await calibrateOperatorDesk(page, host)
    checks.push('还原全部位置同步移除校线结果和测量就绪状态，重新校正后恢复操作')
    const spectrum = await call(page, runPath + '/spectra/0')
    const referenceLineId = spectrum.lines.find(line => line.line_type === 'baseline').id
    const versionsPath = `/api/v1/methods/${fixture.method_id}/versions`
    const versions = await call(page, versionsPath)
    await lineSelect.selectOption(referenceLineId)
    const oldReference = await position(referenceLineId)
    const oldCopper = await position(fixture.line_id)
    await lineSelect.press('Control+ArrowRight')
    assert.equal(await position(referenceLineId), oldReference + 1)
    assert.equal(await position(fixture.line_id), oldCopper + 1)
    const f5 = await correct('reference', 'F5')
    assert.deepEqual(f5.centers, { [referenceLineId]: oldReference })
    assert.equal(await position(referenceLineId), oldReference)
    assert.equal(await position(fixture.line_id), oldCopper)

    await lineSelect.selectOption(fixture.line_id)
    const oldPeak = await position(fixture.line_id)
    await lineSelect.press('Control+ArrowRight')
    assert.equal(await position(fixture.line_id), oldPeak + 1)
    assert.equal(await position(referenceLineId), oldReference)
    const firstF6 = await correct('all', 'F6')
    assert.equal(firstF6.centers[fixture.line_id], oldPeak)
    assert.equal(firstF6.preview.positions.find(row => row.line_id === fixture.line_id).offset_points, -1)
    assert.equal(await position(fixture.line_id), oldPeak)
    const secondF6 = await correct('all', 'F6')
    assert.equal(secondF6.centers[fixture.line_id], oldPeak - 1)
    assert.ok(secondF6.preview.measurement_ready)
    assert.deepEqual(await call(page, versionsPath), versions)

    const settings = await call(page, '/api/v1/settings')
    await call(page, '/api/v1/settings', { analysis: { ...settings.analysis, look_band: true, wait_time_ms: 800 } }, 'PATCH')
    const start = page.waitForResponse(response => new URL(response.url()).pathname === runPath + '/start')
    await host.getByRole('button', { name: '开始测量', exact: true }).click()
    const started = await start
    assert.ok(started.ok(), await started.text())
    const receipt = (await started.json()).measurement_calibration
    assert.deepEqual(receipt.reference_search_points, f5.centers)
    assert.deepEqual(receipt.lines_search_points, secondF6.centers)
    assert.equal(receipt.positions[fixture.line_id].measured_point, oldPeak - 1)
    checks.push('手调后可在 F5 前直接按 F6 预览，F9 仍要求完整校线；测量接用当前校正结果且方法版本未改变')
    const waitLine = id => page.waitForFunction(id => document.querySelector('[aria-label="选择分析谱线"]')?.value === id, id)
    await waitLine(referenceLineId)
    await page.keyboard.press('Space')
    const waitPaused = () => page.waitForFunction(() => document.querySelector('[aria-label="继续测量"]:enabled'))
    await waitPaused()
    const paused = await call(page, runPath)
    assert.equal(paused.checkpoint.line_id, referenceLineId)
    assert.equal(await position(referenceLineId), paused.checkpoint.automatic_position + 1)
    assert.equal(await host.locator('.analysis-inline-review,.analysis-desk-adjustment,.analysis-measurement-status').count(), 0)
    assert.equal(await host.getByLabel('调整后峰位').count(), 0)
    await page.waitForTimeout(950)
    assert.equal((await call(page, runPath)).checkpoint.id, paused.checkpoint.id)
    await page.keyboard.press('Space')
    await waitLine(fixture.line_id)
    await host.getByRole('button', { name: '暂停测量', exact: true }).click()
    await waitPaused()
    assert.equal(await position(fixture.line_id), oldPeak)
    const dot = marker(fixture.line_id).locator('circle').first()
    await dot.click({ trial: true })
    assert.equal(await plot.locator('[data-marker-key]').last().getAttribute('data-marker-key'), fixture.line_id,
      '重叠谱线中当前峰的绿点应绘制在最上层')
    await page.keyboard.press('Control+ArrowRight')
    assert.equal(await position(fixture.line_id), oldPeak + 1)
    const box = await dot.boundingBox()
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
    await page.mouse.down()
    await page.mouse.move(box.x - 60, box.y, { steps: 5 })
    await page.mouse.up()
    const current = (await call(page, runPath)).checkpoint
    assert.equal(await position(fixture.line_id), current.candidate.intermediates.search.window_start + 1)
    await page.keyboard.press('Control+ArrowLeft')
    assert.equal(await position(fixture.line_id), current.candidate.intermediates.search.window_start + 1)
    await page.keyboard.press('Escape')
    assert.equal(await position(fixture.line_id), oldPeak)
    await dot.click({button: 'right'})
    await page.getByRole('menuitem', { name: '移向长波', exact: true }).click()
    assert.equal(await position(fixture.line_id), oldPeak + 1)
    await page.keyboard.press('Escape')
    assert.equal(await position(fixture.line_id), oldPeak)
    if (output) await page.screenshot({ path: path.join(output, 'analysis-desk-paused.png') })
    await page.keyboard.press('Space')
    const calculation = page.getByRole('dialog', { name: '分析计算', exact: true })
    await calculation.waitFor()
    const measured = await call(page, runPath)
    assert.deepEqual(measured.interventions.map(item => item.action), ['discard'])
    assert.equal(measured.line_results.find(item => item.line_id === fixture.line_id).peak_position, oldPeak - 1)
    await call(page, '/api/v1/settings', { analysis: settings.analysis }, 'PATCH')
    checks.push('暂停没有额外操作栏，键盘、拖动绿点和右键移线均在原图生效，移线不越界，Esc 还原后空格继续并自动完成')
    if (output) await page.screenshot({ path: path.join(output, 'analysis-output-options.png') })
    assert.equal(requests, 4, 'measurement loads the preferences and output defaults when needed')
    assert.equal(await calculation.getByRole('checkbox', { name: '保存强度', exact: true }).isChecked(), false)
    const printToText = calculation.getByRole('checkbox', { name: '打印到文本', exact: true })
    assert.equal(await printToText.isChecked(), true)
    await printToText.uncheck()
    const isInitialFit = request => new URL(request.url()).pathname.startsWith(runPath + '/curves/')
      && request.method() === 'POST' && request.postDataJSON()?.initial_only === true
    let automaticFits = 0
    const countFit = request => { if (isInitialFit(request)) automaticFits++ }
    page.on('request', countFit)
    const fitResponse = page.waitForResponse(response => isInitialFit(response.request()))
    await calculation.getByRole('button', { name: '确定', exact: true }).click()
    await host.getByRole('heading', { name: '标准曲线', exact: true }).waitFor()
    const fitted = await fitResponse
    assert.ok(fitted.ok(), await fitted.text())
    const afterFit = await fitted.json()
    const fittedLine = afterFit.curves.lines.find(line => line.line_id === fixture.line_id)
    assert.equal(afterFit.status, 'completed')
    assert.equal(fittedLine.snapshots.length, 1)
    assert.equal(fittedLine.active_curve_snapshot_id, null)
    const published = (await call(page, '/api/v1/analyses/runs/' + fixture.run_id)).curves.lines[0]
      .snapshots.find(snapshot => snapshot.id === fixture.curve_id)
    assert.deepEqual(fittedLine.snapshots[0].fit, published.fit)
    await closeReview()
    await showResults.click()
    await host.getByRole('heading', { name: '标准曲线', exact: true }).waitFor()
    assert.equal(automaticFits, 1)
    page.off('request', countFit)
    const reopened = await call(page, runPath)
    assert.deepEqual(reopened.curves.lines.find(line => line.line_id === fixture.line_id).snapshots, fittedLine.snapshots)
    if (output) await page.screenshot({ path: path.join(output, 'analysis-initial-curve.png') })
    checks.push('草稿显示校线步骤，测量保留强度输出，确认后沿用上次有效曲线，重复显示结果不生成新快照')

    await host.getByRole('tab', { name: '标准点修正' }).click()
    const input = host.getByLabel('修正强度').first()
    const value = Number(await input.inputValue()) + 0.1
    await input.fill(String(value))
    await input.blur()
    const adjustmentSaved = page.waitForResponse(reply => new URL(reply.url()).pathname
      === `${runPath}/curves/${fixture.line_id}/actions`)
    await host.getByRole('button', { name: '保存修正', exact: true }).first().click()
    const manual = await adjustmentSaved
    assert.ok(manual.ok(), await manual.text())
    const manualLine = (await manual.json()).curves.lines.find(line => line.line_id === fixture.line_id)
    assert.equal(manualLine.workspace.points[0].adjusted_intensity, value)
    assert.equal(manualLine.snapshots.length, 1)
    await closeReview()
    await showResults.click()
    await host.getByRole('button', { name: '重新拟合', exact: true }).waitFor()
    assert.ok(await host.getByRole('button', { name: '下一谱线', exact: true }).isDisabled())
    assert.deepEqual((await call(page, runPath)).curves.lines.find(line => line.line_id === fixture.line_id), manualLine)
    checks.push('标准强度人工修正后重开仍待手动重拟，初拟流程不改写修正值和已有曲线')

    await closeReview()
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
    const runsUrl = '**/api/v1/analyses/run-summaries'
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
