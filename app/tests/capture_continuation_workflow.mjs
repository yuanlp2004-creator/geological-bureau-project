import assert from 'node:assert/strict'
import { writeFile } from 'node:fs/promises'
import path from 'node:path'
import { call, navigate, setWorkspaceTheme } from './contract_browser_support.mjs'
import { prepareContinuousCaptureMethod } from './continuous_capture_workflow.mjs'
import { checkCaptureBatchRecords } from './capture_batch_records.mjs'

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

async function checkButtonSpacing(page, desk, label, count, layouts, output) {
  for (const theme of ['light', 'dark']) {
    await setWorkspaceTheme(page, theme)
    for (const [width, height] of [[1240, 720], [1240, 740], [1240, 760], [1240, 761], [1440, 920], [1920, 1080]]) {
      await page.setViewportSize({ width, height })
      const bounds = await panelBounds(desk)
      layouts.push({ label, ...bounds })
      assert.equal(bounds.count, count)
      const { gaps, bottom, endVisible, toastOverControls } = bounds
      assert.ok(Math.min(...gaps) >= 7.9 && Math.max(...gaps) - Math.min(...gaps) < 1, JSON.stringify(bounds))
      assert.ok(bottom <= Math.max(...gaps) + 12 && endVisible && !toastOverControls, JSON.stringify(bounds))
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
  await page.setViewportSize({ width: 1240, height: 720 })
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
  await setup.locator('.sample-number-form input').fill('换样与重测')
  await setup.locator('select[name=anomaly_policy]').selectOption('manual')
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
  checks.push('缺少样号表时原地预录，摄谱编号和异常处置保留，返回后由操作员确认新建')
  const writes = []
  const observe = request => {
    const pathname = new URL(request.url()).pathname
    if (request.method() === 'POST' && /^\/api\/v1\/(acquisitions|dispersion|devices)\//.test(pathname)) writes.push(pathname)
  }
  page.on('request', observe)
  try {
    await checkButtonSpacing(page, desk, '样品摄谱', 5, layouts, output)
    const sample = desk.getByRole('combobox', { name: '样品编号', exact: true })
    const repeats = desk.getByRole('textbox', { name: '重复摄谱', exact: true })
    await button('试样摄谱').click()
    await status('between_repeats')
    assert.equal(await sample.inputValue(), `task:${first.id}`)
    assert.equal(await repeats.inputValue(), '2')
    assert.equal(writes.filter(url => url.endsWith('/start')).length, 1)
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

    const preheat = post('/preheat')
    await button('预热摄谱').click()
    assert.ok((await preheat).ok())
    await button('返回正式任务').waitFor()
    await status('completed')
    await button('返回正式任务').click()
    await button('返回正式任务').waitFor({ state: 'hidden' })
    assert.equal(await sample.inputValue(), `queue:${queue.items[1].id}`)
    assert.equal(writes.filter(url => url.endsWith('/queue-sample')).length, 0)
    checks.push('换样时可先预热，返回后仍是同一个待测样号，未额外建单')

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
    await checkCaptureBatchRecords(page, previous, writes, checks)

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
    checks.push('三种摄谱的四按钮和五按钮均匀分布，检查明暗主题、最小高度、760 断点两侧和大窗口')
  } finally {
    await writeFile(path.join(output, 'panel-layout.json'), JSON.stringify(layouts, null, 2))
    page.off('request', observe)
  }
}
