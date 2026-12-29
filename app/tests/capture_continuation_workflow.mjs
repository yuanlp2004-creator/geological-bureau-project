import assert from 'node:assert/strict'
import { readFile, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { call, navigate, setWorkspaceTheme } from './contract_browser_support.mjs'
import { prepareContinuousCaptureMethod } from './continuous_capture_workflow.mjs'
import { checkCaptureBatchRecords } from './capture_batch_records.mjs'
import { waitForSpectrumInk } from './legacy_desk_test_support.mjs'

async function panelBounds(desk) {
  return desk.locator('.spectroscopy-controls').evaluate(async controls => {
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
    const bounds = el => el.getBoundingClientRect()
    const panel = bounds(controls.closest('fieldset'))
    const group = bounds(controls)
    const messages = bounds(document.querySelector('[data-testid="runtime-messages"]'))
    const toast = document.querySelector('.toast')?.getBoundingClientRect()
    const buttons = [...controls.querySelectorAll('button')].map(bounds)
    const gaps = buttons.slice(1).map((button, i) => button.top - buttons[i].bottom)
    const last = buttons.at(-1)
    return {
      width: innerWidth, height: innerHeight, theme: document.documentElement.dataset.theme,
      count: buttons.length, gaps, top: buttons[0].top - group.top, bottom: panel.bottom - last.bottom,
      endVisible: last.bottom <= Math.min(panel.bottom, messages.top) + 1,
      stopVisible: buttons.at(-2).bottom <= Math.min(panel.bottom, messages.top) + 1,
      toastOverControls: Boolean(toast && toast.right > group.left && toast.left < group.right &&
        toast.bottom > group.top && toast.top < group.bottom)
    }
  })
}

async function checkRecordDock(desk) {
  const dimensions = () => desk.locator('.legacy-dock-body').evaluate(body => {
    const box = selector => body.querySelector(selector).getBoundingClientRect()
    const plot = box('.spectroscopy-view')
    const operator = box('.spectroscopy-operator')
    return { records: box('.legacy-record-dock').width, plot: plot.width, operator: operator.width,
      right: operator.right, seam: operator.left - plot.right }
  })
  const before = await dimensions()
  assert.ok(before.records > 0 && before.plot > 0 && before.operator > 0)
  await desk.getByRole('button', { name: '隐藏样品面板' }).click()
  const hidden = await dimensions()
  assert.equal(hidden.records, 0)
  assert.ok(Math.abs(hidden.plot - before.plot - before.records) < 1, JSON.stringify({ before, hidden }))
  assert.equal(hidden.operator, before.operator)
  assert.equal(hidden.right, before.right)
  assert.ok(Math.abs(hidden.seam) < 1)
  await desk.getByRole('button', { name: '恢复面板', exact: true }).click()
  assert.deepEqual(await dimensions(), before)
}

async function checkButtonSpacing(page, desk, label, count, layouts, output) {
  for (const theme of ['light', 'dark']) {
    await setWorkspaceTheme(page, theme)
    for (const [width, height] of [[1060, 680], [1240, 720], [1240, 740], [1240, 760], [1240, 761], [1440, 900], [1440, 920], [1920, 1080]]) {
      await page.setViewportSize({ width, height })
      const bounds = await panelBounds(desk)
      layouts.push({ label, ...bounds })
      assert.equal(bounds.count, count)
      const { gaps, bottom, endVisible, toastOverControls } = bounds
      assert.ok(Math.min(...gaps) >= 7.9 && Math.max(...gaps) - Math.min(...gaps) < 1, JSON.stringify(bounds))
      assert.ok(Math.max(...gaps) <= 18.1 && bounds.stopVisible, JSON.stringify(bounds))
      assert.ok(bottom <= Math.max(...gaps) + 12 && endVisible && !toastOverControls, JSON.stringify(bounds))
      if (height === 720) await checkRecordDock(desk)
      if (height === 720 && label === '色散摄谱') await page.screenshot({ path: path.join(output, `dispersion-${count}-${theme}.png`) })
    }
  }
  await setWorkspaceTheme(page, 'light')
  await page.setViewportSize({ width: 1240, height: 720 })
  if (count === 5) {
    await page.getByRole('button', { name: '展开信息记录', exact: true }).click()
    const expanded = await panelBounds(desk)
    layouts.push({ label, expanded: true, ...expanded })
    assert.ok(expanded.stopVisible && expanded.endVisible, JSON.stringify(expanded))
    await page.getByRole('button', { name: '收起信息记录', exact: true }).click()
  }
}

async function calibrateMovedCaptureLine(page, desk, selector, taskId, lineId, point) {
  const endpoint = `/api/v1/acquisitions/tasks/${taskId}/observation-calibration`
  const received = page.waitForResponse(response => response.request().method() === 'POST'
    && new URL(response.url()).pathname === endpoint, { timeout: 6000 })
  await selector.press('F6')
  const reply = await received
  assert.ok(reply.ok(), await reply.text())
  const input = reply.request().postDataJSON()
  assert.equal(input.scope, 'all')
  assert.equal(input.prior_positions[lineId], point)
  const result = (await reply.json()).positions.find(item => item.id === lineId)
  assert.equal(result?.found, true)
  await desk.locator(`[data-marker-kind="located"][data-marker-key="${lineId}"][data-marker-position="${result.point + 1}"]`)
    .waitFor({ state: 'attached', timeout: 5000 })
  return result.point
}

async function checkEvaporationLineMoves(page, open, checks, output) {
  const base = '/api/v1/acquisitions/tasks'
  const current = await call(page, '/api/v1/methods/current')
  const method = await call(page, '/api/v1/methods', { name: '蒸发手动移线 QA', conditions: {
    selected_ccds: [0], exposure_mode: 'simple_mean', frame_count: 2, dark_frame_count: 0,
    angle_exposures: [{ angle_deg: 4, storage_mode: 'averaged', start_frame: 1, end_frame: 2 }],
  } })
  const line = JSON.parse(await readFile(new URL('./fixtures/station17-line.json', import.meta.url), 'utf8'))
  await call(page, `/api/v1/methods/${method.id}/lines`, line)
  await call(page, `/api/v1/methods/${method.id}/lines`,
    { ...line, element: 'Fe', wavelength_nm: 255.5, actual_wavelength_nm: 255.5 })
  const draft = await call(page, `/api/v1/methods/${method.id}`)
  const reference = draft.version.lines.find(item => item.reference_baseline)
  const copper = draft.version.lines.find(item => item.element === 'Cu')
  const iron = draft.version.lines.find(item => item.element === 'Fe')
  assert.ok(reference && copper && iron)
  await call(page, `/api/v1/methods/${method.id}`, { conditions: {
    angle_exposures: [[4, [reference.id, copper.id]], [17, [iron.id]]].map(([angle_deg, line_ids]) => ({
      angle_deg, line_ids, storage_mode: 'averaged', start_frame: 1, end_frame: 2,
      ccd_indices: [0], dispersion_calibration_id: draft.version.conditions.dispersion_calibration_id,
    })),
  } }, 'PATCH')
  await call(page, `/api/v1/methods/${method.id}/publish`, {})
  await call(page, '/api/v1/methods/current', { method_id: method.id })

  try {
    const mode = 'evaporation-acquisition'
    const task = await call(page, '/api/v1/acquisitions/evaporation-sessions', {
      name: '蒸发临时移线', frame_count: 2, dark_frame_count: 0,
    })
    const first = task.capture_turns.find(turn => turn.angle_deg === 4)
    assert.ok(first)
    await open(mode, '蒸发摄谱', task)
    const host = page.getByTestId(`${mode}-page`)
    const desk = host.locator('.legacy-capture-desk:visible')
    const button = name => desk.getByRole('button', { name, exact: true })
    const turn = desk.getByRole('navigation', { name: '转角摄谱页面' }).getByRole('button', { name: /4°/ })
    await turn.click()
    await button('仅摄本转角').click()
    await host.locator('.legacy-capture-desk:visible[data-status="completed"]').waitFor({ timeout: 15000 })
    const captured = await call(page, `${base}/${first.id}`)
    assert.ok(captured.result_sha256)
    assert.ok(captured.capture_turns.some(item => item.status === 'draft'))

    const url = `${base}/${first.id}/observation-lines?turn_index=${first.turn_index}`
    const observation = await call(page, url)
    const ref = observation.lines.find(item => item.id === reference.id)
    const ordinary = observation.lines.find(item => item.id === copper.id)
    assert.ok(ref && ordinary)
    assert.equal(ref.ccd_index, ordinary.ccd_index)
    const dropdown = desk.getByRole('combobox', { name: '选择谱线', exact: true })
    const marker = item => desk.locator(`[data-marker-kind="located"][data-marker-key="${item.id}"]`)
    const position = (item, delta = 0) => marker(item)
      .and(desk.locator(`[data-marker-position="${item.point_index + 1 + delta}"]`)).waitFor({ state: 'attached', timeout: 5000 })
    await Promise.all([position(ref), position(ordinary)])

    const writes = []
    const observe = request => {
      const { pathname } = new URL(request.url())
      if (pathname.startsWith('/api/') && !['GET', 'HEAD', 'OPTIONS'].includes(request.method())
        && !(request.method() === 'POST' && pathname === `${base}/${first.id}/observation-calibration`))
        writes.push(`${request.method()} ${pathname}`)
    }
    page.on('request', observe)
    try {
      await dropdown.selectOption(ordinary.id)
      await button('谱线右移一点').click()
      await Promise.all([position(ref), position(ordinary, 1)])
      await button('谱线左移一点').click()
      await position(ordinary)
      await dropdown.selectOption(ref.id)
      await marker(ref).press('Control+ArrowRight')
      await Promise.all([position(ref, 1), position(ordinary, 1)])
      await marker(ref).press('Control+ArrowLeft')
      await Promise.all([position(ref), position(ordinary)])
      await dropdown.selectOption(ordinary.id)
      await dropdown.press('Control+ArrowRight')
      await desk.getByRole('textbox', { name: '定位谱线', exact: true }).press('Control+ArrowRight')
      await Promise.all([position(ref), position(ordinary, 1)])
      await dropdown.selectOption(ref.id)
      await button('谱线右移一点').click()
      await Promise.all([position(ref, 1), position(ordinary, 2)])
      await marker(ref).locator('circle').click({ button: 'right' })
      await page.getByRole('menuitem', { name: '还原实际位置', exact: true }).click()
      await Promise.all([position(ref), position(ordinary, 1)])
      await marker(ordinary).locator('circle').click({ button: 'right' })
      await page.getByRole('menuitem', { name: '还原全部位置', exact: true }).click()
      await Promise.all([position(ref), position(ordinary)])
      await dropdown.selectOption(ref.id)
      await button('谱线左移一点').click()
      await Promise.all([position(ref, -1), position(ordinary, -1)])
      assert.equal(await button('保存位置').count(), 0)
      const point = ref.point_index - 1
      const detailUrl = `/api/v1/spectra/sample:${captured.samples[0].id}/point-details?ccd=0&point=${point}`
      const stored = await call(page, detailUrl)
      const shifted = await call(page, detailUrl + '&reference_offset_points=1')
      assert.deepEqual(shifted.rows, stored.rows)
      assert.notEqual(shifted.wavelength_nm, stored.wavelength_nm)
      const wave = shifted.wavelength_nm.toFixed(4) + ' nm'
      await marker(ref).locator('circle').hover()
      await desk.locator('.capture-plot-readout').filter({ hasText: wave }).waitFor({ timeout: 5000 })
      await desk.locator('.spectrum-point-compact').getByText(wave, { exact: true }).waitFor({ timeout: 5000 })
      await page.screenshot({ path: path.join(output, 'evaporation-line-move.png') })
      await calibrateMovedCaptureLine(page, desk, dropdown, first.id, ref.id, point)

      await button('结束').click()
      await host.locator(`[data-task-id="${task.id}"] .task-open`).click()
      await turn.click()
      await Promise.all([position(ref), position(ordinary)])
      assert.equal((await call(page, `${base}/${first.id}`)).result_sha256, captured.result_sha256)
      assert.deepEqual(await call(page, url), observation)
      await button('结束').click()
      assert.deepEqual(writes, [])
    } finally {
      page.off('request', observe)
    }
  } finally {
    await call(page, '/api/v1/methods/current', { method_id: current.method_id })
  }
  checks.push('蒸发摄谱普通线微调一 CCD 点，参考线整体平移，退出再进复位且没有写请求')
  checks.push('蒸发摄谱在所选谱线下拉直接按 F6，按未保存的当前线位寻峰')
}

export async function checkCaptureContinuation(page, checks, output) {
  const button = name => page.getByRole('button', { name, exact: true })
  const desk = page.locator('.legacy-capture-desk:visible')
  const status = state => page.locator(`.legacy-capture-desk:visible[data-status="${state}"]`).waitFor({ timeout: 20000 })
  const post = suffix => page.waitForResponse(r => new URL(r.url()).pathname.endsWith(suffix) && r.request().method() === 'POST')
  const open = async (mode, label, task) => {
    await page.reload()
    await navigate(page, 'analysis-tests', label, `[data-testid="${mode}-page"]`)
    await page.getByTestId(`${mode}-page`).locator(`[data-task-id="${task.id}"] .task-open`).click()
    await desk.waitFor()
  }
  await page.setViewportSize({ width: 1440, height: 900 })
  await prepareContinuousCaptureMethod(page)
  const base = '/api/v1/acquisitions/tasks'
  const queue = await call(page, '/api/v1/sample-queues', { name: '连续换样', items: [
    { pre_name: 'QA01', repeats: 2 }, { pre_name: 'S1', repeats: 1 }, { pre_name: 'QA03', repeats: 1 }
  ] })
  const layouts = []
  await call(page, '/api/v1/sample-queues/current', { queue_id: null }, 'PUT')
  await page.reload()
  await navigate(page, 'analysis-tests', '样品摄谱', '[data-testid="sample-acquisition-page"]')
  await button('新建任务').click()
  const setup = page.getByRole('dialog', { name: '样品摄谱', exact: true })
  await setup.locator('.sample-number-form input').fill('铜样 01')
  const policy = setup.getByRole('combobox', { name: '采集故障处置', exact: true })
  const retries = setup.getByRole('combobox', { name: '故障自动重采次数', exact: true })
  assert.match(await setup.locator('.field-hint').innerText(), /基线和峰位异常在样品分析时提示，不会触发重采或停机/)
  assert.equal(await policy.inputValue(), 'warn')
  assert.equal(await policy.locator('option:checked').innerText(), '报告故障，不自动重采')
  assert.equal(await retries.inputValue(), '0')
  assert.equal(await retries.isDisabled(), true)
  await setup.screenshot({ path: path.join(output, 'sample-setup.png'), animations: 'disabled', caret: 'hide' })
  await page.setViewportSize({ width: 1240, height: 720 })
  await setup.locator('.sample-number-form input').fill('换样与重测')
  await policy.selectOption('stop')
  assert.match(await setup.locator('.field-hint').innerText(), /重采会再次激发/)
  assert.equal(await retries.inputValue(), '0')
  await retries.selectOption('1')
  await setup.getByRole('button', { name: '取消', exact: true }).click()
  await button('新建任务').click()
  assert.equal(await policy.inputValue(), 'warn')
  assert.equal(await retries.inputValue(), '0')
  await policy.selectOption('manual')
  await retries.selectOption('2')
  await policy.selectOption('warn')
  assert.equal(await retries.inputValue(), '0')
  assert.equal(await retries.isDisabled(), true)
  await policy.selectOption('manual')
  assert.equal(await retries.inputValue(), '0')
  await button('确定').click()
  await setup.getByRole('button', { name: '预录样号', exact: true }).click()
  const editor = page.getByRole('dialog', { name: '预录样号', exact: true })
  await editor.locator('.queue-context-controls select').first().selectOption(String(queue.id))
  await editor.getByRole('button', { name: '确认', exact: true }).click()
  await editor.waitFor({ state: 'hidden' })
  assert.equal(await setup.locator('.sample-number-form input').inputValue(), '换样与重测')
  assert.equal(await setup.locator('select[name=anomaly_policy]').inputValue(), 'manual')
  assert.equal(await setup.getByRole('alert').count(), 0)
  const created = post('/sample-sessions')
  await button('确定').click()
  const first = await (await created).json()
  assert.equal(first.queue_id, queue.id)
  assert.equal(first.status, 'draft')
  assert.equal(first.monitoring.retry_limit, 0)
  assert.equal(first.monitoring.anomaly_policy, 'manual')
  checks.push('缺少样号表时原地预录，摄谱编号和采集故障处置保留，返回后由操作员确认新建')
  const writes = []
  const observe = request => {
    const pathname = new URL(request.url()).pathname
    if (request.method() === 'POST' && /^\/api\/v1\/(acquisitions|dispersion|devices)\//.test(pathname)
      && !pathname.endsWith('/observation-calibration')) writes.push(pathname)
  }
  page.on('request', observe)
  try {
    await checkButtonSpacing(page, desk, '样品摄谱', 5, layouts, output)
    const sample = desk.getByRole('combobox', { name: '样品编号', exact: true })
    const repeats = desk.getByRole('textbox', { name: '重复摄谱', exact: true })
    await button('试样摄谱').click()
    await status('between_repeats')
    const firstRepeat = await call(page, `${base}/${first.id}`)
    assert.equal(await desk.locator('.legacy-running-state').count(), 0)
    checks.push('基线和峰位异常移至样品分析提示，故障重采默认零次，等待下一次重复时无倒计时')
    assert.equal(await sample.inputValue(), `task:${first.id}`)
    assert.equal(await repeats.inputValue(), '2')
    assert.equal(writes.filter(url => url.endsWith('/start')).length, 1)
    await button('结束').click()
    await open('sample-acquisition', '样品摄谱', first)
    await status('between_repeats')
    assert.equal(await sample.inputValue(), `task:${first.id}`)
    const reopened = await call(page, `${base}/${first.id}`)
    assert.equal(reopened.completed_repeats, 1)
    assert.equal(reopened.samples[0].result_sha256, firstRepeat.samples[0].result_sha256)
    assert.equal(writes.length, 1)
    const lines = desk.getByRole('combobox', { name: '选择谱线', exact: true })
    const turn = firstRepeat.turns.plan[0].turn_index
    const linesUrl = `${base}/${first.id}/observation-lines?turn_index=${turn}&repeat_index=0`
    const original = await call(page, linesUrl)
    const { id, point_index: originalPoint } = original.lines[0]
    await lines.selectOption(id)
    assert.equal(await lines.inputValue(), id)
    await lines.press('Control+ArrowRight')
    const corrected = await calibrateMovedCaptureLine(page, desk, lines, first.id, id, originalPoint + 1)
    assert.deepEqual((await call(page, linesUrl)).saved_positions, {})
    checks.push('样品摄谱在所选谱线下拉微调后直接按 F6，使用当前线位且此时未保存')
    const moved = page.waitForResponse(response => response.request().method() === 'PUT' && response.url().endsWith('/saved-positions'))
    await button('保存位置').click()
    const savedPosition = (await (await moved).json()).positions[id]
    assert.equal(savedPosition, corrected)
    await button('结束').click()
    await open('sample-acquisition', '样品摄谱', first)
    const savedLines = await call(page, linesUrl)
    assert.equal(savedLines.saved_positions[id], savedPosition)
    await lines.selectOption(id)
    await desk.locator('[aria-label*="样品保存位置"]').first().waitFor({ state: 'attached' })
    await page.screenshot({ path: path.join(output, 'capture-saved-position.png') })
    checks.push('退出后重新打开同一未完成任务，已完成的重复及谱带哈希保留，手动移动并保存的线位可回读，期间无新激发')
    await button('试样摄谱').click()
    await status('completed')
    await desk.getByText('待测样号:', { exact: true }).waitFor({ timeout: 5000 })
    assert.equal(await sample.inputValue(), `queue:${queue.items[1].id}`)
    assert.equal(await repeats.inputValue(), '1')
    assert.equal(await button('试样摄谱').isEnabled(), true)
    assert.equal((await call(page, base)).filter(item => item.queue_id === queue.id).length, 1)
    const previous = await call(page, `${base}/${first.id}`)
    assert.equal(previous.samples.length, 2)
    assert.equal(writes.filter(url => url.endsWith('/queue-sample') || url.includes('/devices/')).length, 0)
    await page.screenshot({ path: path.join(output, 'next-sample.png') })
    checks.push('全部重复和双转角完成后，只切换待测样号及次数，保留已测结果，无建单、测试和自动激发')
    await button('结束').click()
    await open('sample-acquisition', '样品摄谱', first)
    await desk.getByText('待测样号:', { exact: true }).waitFor()
    assert.equal(await sample.inputValue(), `queue:${queue.items[1].id}`)
    await lines.locator(`option[value="${id}"]`).waitFor({ state: 'attached' })
    await desk.getByText('正在读取已保存谱带…', { exact: true }).waitFor({ state: 'hidden' })
    assert.equal(writes.length, 2)
    await page.screenshot({ path: path.join(output, 'capture-reopened-task.png') })
    checks.push('已完成首样后退出再进工作台，恢复待测样号且不新建任务、不测试设备、不激发')

    const firstPreview = button('记录 1 的样品含量')
    await firstPreview.click()
    await desk.getByRole('region', { name: '已完成样品含量' }).waitFor()
    const preheat = post('/preheat')
    await button('预热摄谱').click()
    assert.ok((await preheat).ok())
    await button('返回正式任务').waitFor()
    await status('completed')
    await desk.locator('.spectrum-inspector[aria-label*="预热燃烧谱图"]').waitFor()
    await waitForSpectrumInk(desk)
    assert.equal(await desk.locator('.capture-concentrations, .spectrum-concentration-toggle button').count(), 0)
    await button('返回正式任务').click()
    await button('返回正式任务').waitFor({ state: 'hidden' })
    await firstPreview.waitFor()
    assert.equal(await firstPreview.getAttribute('aria-expanded'), 'false')
    assert.equal(await sample.inputValue(), `queue:${queue.items[1].id}`)
    assert.equal(writes.filter(url => url.endsWith('/queue-sample')).length, 0)
    checks.push('换样时可先预热，预热谱图有曲线且不显示正式含量，返回后含量收起、待测样号不变且未额外建单')

    await desk.getByRole('button', { name: /17°.*已采/ }).click()
    const ready = post('/queue-sample')
    const start = post('/start')
    await sample.evaluate(select => {
      const values = window.__handoffSamples = []
      const frame = () => {
        if (window.__handoffSamples !== values) return
        const option = select.selectedOptions[0]?.textContent.trim()
        if (option !== values.at(-1)) values.push(option)
        requestAnimationFrame(frame)
      }
      frame()
    })
    await button('试样摄谱').click()
    const second = await (await ready).json()
    assert.equal(second.status, 'draft')
    assert.equal(second.name, first.name)
    assert.equal(second.sample_name, 'S1')
    assert.equal(second.sample_kind, 'standard')
    const started = await start
    assert.equal(new URL(started.url()).pathname, `${base}/${second.id}/start`)
    assert.equal(new URL(started.url()).searchParams.get('turn_index'), '0')
    assert.equal(started.status(), 200)
    await page.waitForFunction(id => document.querySelector('.legacy-capture-desk select[aria-label="样品编号"]')?.value === 'queue:' + id, queue.items[2].id)
    const changes = await page.evaluate(() => {
      const values = window.__handoffSamples
      delete window.__handoffSamples
      return values
    })
    assert.equal(changes[0], 'S1')
    assert.ok(changes.every(value => value === 'S1' || value === 'QA03'), JSON.stringify(changes))
    checks.push('逐帧核对启动过程，预选样号未回显上一号或空白')
    const measured = await call(page, '/api/v1/sample-queues/current')
    assert.equal(measured.items[0].spectrum_hash, previous.result_sha256)
    assert.ok(measured.items[1].spectrum_hash)
    assert.equal(measured.items[2].spectrum_hash, null)
    checks.push('只点一次试样摄谱，下一样品沿用批次且从首角开始，上一样品哈希不变')
    await checkCaptureBatchRecords(page, previous, second.id, writes, checks)

    await call(page, `/api/v1/sample-queues/${queue.id}`, {
      items: measured.items.map(({ id, pre_name, repeats }, i) => ({ id, pre_name: i === 2 ? 'QA04' : pre_name, repeats }))
    }, 'PATCH')
    const changed = post('/queue-sample')
    await button('试样摄谱').click()
    assert.equal((await changed).status(), 409)
    await sample.locator('option', { hasText: 'QA04' }).waitFor({ state: 'attached' })
    assert.equal(writes.filter(url => url.endsWith('/start')).length, 3)
    const manual = post('/queue-sample')
    await button('下一样品').click()
    const third = await (await manual).json()
    assert.equal(third.sample_name, 'QA04')
    await status('draft')
    assert.equal(writes.filter(url => url.endsWith('/start')).length, 3)
    checks.push('后台改名后拒绝错号激发，刷新后可手动准备改名样品')
    await button('试样摄谱').click()
    await status('completed')
    await page.getByText('已到样品编号表尾部', { exact: true }).first().waitFor()
    assert.equal(await sample.inputValue(), `task:${third.id}`)
    assert.equal(await button('试样摄谱').isDisabled(), true)
    assert.equal(writes.filter(url => url.endsWith('/start')).length, 4)
    checks.push('到样号表尾部给出提示，保留最后的记录，未回卷或自动激发')
    await button('结束').click()

    // The two-frame continuous simulator above can finish between two UI polls.
    const timed = await call(page, base, { name: '燃弧时间与旧任务重采提示', burn_frame_count: 20,
      dark_frame_count: 3, sampling_period_seconds: 2, burn_cycle_seconds: 2, anomaly_policy: 'stop', retry_limit: 1 })
    await open('sample-acquisition', '样品摄谱', timed)
    await desk.getByText('故障自动重采上限 1 次', { exact: true }).waitFor()
    await button('试样摄谱').click()
    const progress = desk.locator('.legacy-running-state')
    await progress.filter({ hasText: /激发燃弧 .*% · 剩余约 [1-9]\d* 秒/ }).waitFor({ timeout: 10000 })
    const live = await panelBounds(desk)
    assert.ok(live.stopVisible && live.endVisible, JSON.stringify(live))
    await page.screenshot({ path: path.join(output, 'sample-burn-remaining.png') })
    await button('停止摄谱').click()
    await status('stopped')
    assert.equal(await progress.count(), 0)
    await button('结束').click()
    checks.push('旧任务显示故障自动重采上限，燃弧阶段显示剩余秒数并在停机后清除')

    for (const [mode, label, endpoint, options] of [
      ['sample-acquisition', '样品摄谱', base, { countdown_seconds: 15 }],
      ['evaporation-acquisition', '蒸发摄谱', base, { task_kind: 'evaporation', countdown_seconds: 15 }],
      ['dispersion', '色散摄谱', '/api/v1/dispersion/tasks', { frame_count: 25 }]
    ]) {
      const task = await call(page, endpoint, { name: label + '停止重测', ...options })
      await open(mode, label, task)
      await checkButtonSpacing(page, desk, label, 4, layouts, output)
      const running = post('/start')
      await button('试样摄谱').click()
      assert.ok((await running).ok())
      await desk.locator('[data-command=stop]:enabled').waitFor()
      assert.equal(await button('隐藏摄谱窗口').isDisabled(), true)
      if (mode === 'dispersion') assert.equal(await button('关闭窗口').isDisabled(), true)
      await button('展开信息记录').click()
      const expanded = await panelBounds(desk)
      layouts.push({ label, expanded: true, ...expanded })
      if (mode === 'dispersion') await page.screenshot({ path: path.join(output, 'dispersion-log.png') })
      assert.ok(expanded.stopVisible && expanded.endVisible, JSON.stringify(expanded))
      await button('收起信息记录').click()
      const stopped = post('/stop')
      await button('停止摄谱').click()
      assert.ok((await stopped).ok())
      await status('stopped')
      const stoppedBounds = await panelBounds(desk)
      assert.equal(stoppedBounds.toastOverControls, false)
      if (mode === 'dispersion') await page.screenshot({ path: path.join(output, 'dispersion-stopped.png') })
      const before = writes.length
      const retest = post('/retest')
      await button('同条件重测').click()
      const draft = await (await retest).json()
      assert.notEqual(draft.id, task.id)
      assert.equal(draft.status, 'draft')
      await status('draft')
      assert.equal(await button('试样摄谱').isEnabled(), true)
      assert.deepEqual(writes.slice(before), [`${endpoint}/${task.id}/retest`])
      assert.equal((await call(page, `${endpoint}/${task.id}`)).status, 'stopped')
      assert.equal(await button('隐藏摄谱窗口').isEnabled(), true)
      // A second manual stop tests the direct start route independently of draft-only retest.
      const startDraft = post('/start')
      await button('试样摄谱').click()
      assert.ok((await startDraft).ok())
      await desk.locator('[data-command=stop]:enabled').waitFor()
      await button('停止摄谱').click()
      await status('stopped')
      const directRetest = post('/retest')
      const directStart = post('/start')
      await button('试样摄谱').click()
      const retried = await (await directRetest).json()
      const startedAgain = await directStart
      assert.equal(new URL(startedAgain.url()).pathname, `${endpoint}/${retried.id}/start`)
      assert.ok(startedAgain.ok())
      assert.notEqual(retried.id, draft.id)
      await desk.locator('[data-command=stop]:enabled').waitFor()
      await button('停止摄谱').click()
      await status('stopped')
      assert.equal((await call(page, `${endpoint}/${draft.id}`)).status, 'stopped')
      checks.push(`${label}停机后直接点击试样摄谱，独立建单并启动，原任务保留`)
      await button('结束').click()
      checks.push(`${label}的停止入口始终在场，停止后单击同条件重测，只生成独立草稿`)
    }
    for (const [mode, label, endpoint] of [
      ['evaporation-acquisition', '蒸发摄谱', '/api/v1/acquisitions/evaporation-sessions'],
      ['dispersion', '色散摄谱', '/api/v1/dispersion/capture-sessions']
    ]) {
      const task = await call(page, endpoint, { name: label + '五按钮排布', frame_count: 2, dark_frame_count: 0 })
      await open(mode, label, task)
      await checkButtonSpacing(page, desk, label, 5, layouts, output)
      await button('结束').click()
    }
    checks.push('三种摄谱的四按钮和五按钮在明暗主题、窄窗、760 断点两侧和大窗均匀间隔 8–18 px，停机与结束可见')
    await checkEvaporationLineMoves(page, open, checks, output)

    // Replay a saved repeat, then a live warning and a terminal failure. No extra excitation.
    const notice = '燃烧第 2 帧短收，已用第 1、3 帧逐点平均补偿'
    const saved = { ...firstRepeat, samples: [{ ...firstRepeat.samples[0], compensation_notice: notice }] }
    const warning = '燃烧第 2 帧短收，等待收尾确认'
    const error = '本轮多次缺帧，无法补偿，未生成正式谱带'
    const routePattern = '**/api/v1/acquisitions/tasks**'
    let current = saved
    const replay = async route => {
      const request = route.request()
      const path = new URL(request.url()).pathname
      if (request.method() === 'GET') return route.fulfill({ json: path === base ? [current] : current })
      if (path.endsWith('/start')) {
        current = { ...saved, status: 'burn', sampling_period_seconds: 1,
          monitoring: { ...saved.monitoring, state: { ...saved.monitoring.state, status: 'alert',
            last_anomalies: ['frame_fault'], last_summary: warning } } }
      } else if (path.endsWith('/step')) {
        current = { ...current, status: 'failed', failure_code: 'sample_frame_gap', failure_message: error }
      } else return route.abort()
      return route.fulfill({ json: current })
    }
    await page.route(routePattern, replay)
    try {
      await open('sample-acquisition', '样品摄谱', saved)
      const dialog = page.getByRole('alertdialog')
      await desk.getByText('燃烧第 2 帧缺失，已自动补偿', { exact: true }).waitFor({ timeout: 5000 })
      assert.equal(await desk.locator('.capture-record-table .compensation-icon').getAttribute('title'), notice)
      assert.equal(await dialog.count(), 0)
      await button('试样摄谱').click()
      await desk.getByText(warning, { exact: true }).first().waitFor({ timeout: 5000 })
      assert.equal(await dialog.count(), 0)
      await dialog.getByText(error, { exact: true }).waitFor({ timeout: 5000 })
      await dialog.getByRole('button', { name: '知道了' }).click()
      await desk.getByRole('alert').filter({ hasText: error }).waitFor({ timeout: 5000 })
      await open('sample-acquisition', '样品摄谱', current)
      assert.equal(await dialog.count(), 0)
      checks.push('已补偿样号显示来源，短收告警不打断，采集失败弹一次，重看历史不再弹窗')
    } finally {
      await page.unroute(routePattern, replay)
      await page.reload()
      await page.getByTestId('workspace').waitFor()
    }
  } finally {
    await writeFile(path.join(output, 'panel-layout.json'), JSON.stringify(layouts, null, 2))
    page.off('request', observe)
  }
}
