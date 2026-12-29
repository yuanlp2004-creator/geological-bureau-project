import assert from 'node:assert/strict'
import { readFile, readdir } from 'node:fs/promises'
import path from 'node:path'
import { call, navigate } from './contract_browser_support.mjs'
import { prepareContinuousCaptureMethod } from './continuous_capture_workflow.mjs'
import { waitForSpectrumInk } from './legacy_desk_test_support.mjs'

const tasks = '/api/v1/acquisitions/tasks'
const lines = id => `${tasks}/${id}/observation-lines?turn_index=0&repeat_index=0`

// Build the historical case with two separately saved sessions for one queue.
async function measureSession(page, name, expected) {
  const draft = await call(page, '/api/v1/acquisitions/sample-sessions', { name })
  assert.equal(draft.sample_name, expected)
  const url = `${tasks}/${draft.id}`
  await call(page, url + '/start', {})
  for (let i = 0; i < 12; i++) {
    const task = await call(page, url + '/step?single_repeat=true', {})
    if (task.status === 'completed') return task
  }
  assert.fail(`${name} did not finish`)
}

export async function seedQueueContinuation(page) {
  await prepareContinuousCaptureMethod(page, 'full_interval', '整队列续测 QA')
  const queue = await call(page, '/api/v1/sample-queues', {
    name: '五个样号', items: ['A001', 'A002', 'A003', 'A004', 'A005'].map(pre_name =>
      ({ pre_name, repeats: pre_name === 'A003' ? 2 : 1 }))
  })
  await call(page, '/api/v1/sample-queues/current', { queue_id: queue.id }, 'PUT')
  const first = await measureSession(page, '队列首批', 'A001')
  const second = await measureSession(page, '队列续批', 'A002')
  const { id, point_index } = (await call(page, lines(second.id))).lines[0]
  const positions = { [id]: point_index + 1 }
  await call(page, `${tasks}/${second.id}/saved-positions`, {
    turn_index: 0, repeat_index: 0, positions, previous_positions: {}
  }, 'PUT')
  return { queue, first, second, positions }
}

export async function checkQueueContinuation(page, checks, output) {
  await page.setViewportSize({ width: 1440, height: 900 })
  const { queue, first, second, positions } = await seedQueueContinuation(page)
  const directory = (await call(page, '/api/v1/settings/work-directory')).directory
  const file = task => path.join(directory, task.name + '.cmt')
  const original = await readFile(file(first))
  const files = () => readdir(directory).then(names => names.filter(name => name.endsWith('.cmt')).sort())
  const before = await files()
  assert.deepEqual(before, [first, second].map(task => path.basename(file(task))).sort())

  const host = page.getByTestId('sample-acquisition-page')
  const desk = host.locator('.legacy-capture-desk:visible')
  const button = name => desk.getByRole('button', { name, exact: true })
  const sample = desk.getByRole('combobox', { name: '样品编号', exact: true })
  const writes = []
  const observe = request => {
    const url = new URL(request.url()).pathname
    if (request.method() === 'POST' && /^\/api\/v1\/(acquisitions|devices)\//.test(url)
      && !url.endsWith('/observation-calibration')) writes.push(url)
  }
  const showList = async (task, completed, reload = true) => {
    if (reload) {
      await page.reload()
      await navigate(page, 'analysis-tests', '样品摄谱', '[data-testid="sample-acquisition-page"]')
    }
    const rows = host.locator('.spectroscopy-task-table tbody tr[data-task-id]')
    const row = rows.filter({ hasText: `${completed}/5` })
    await row.waitFor({ timeout: 8000 })
    assert.equal(await rows.count(), 1)
    assert.equal(await row.getAttribute('data-task-id'), String(task.id))
    assert.equal(await row.locator('.task-status-badge').innerText(), completed === 5 ? '已完成' : '未完成')
    const open = row.locator('.task-open')
    assert.equal(await open.innerText(), completed === 5 ? '打开工作台' : '继续摄谱')
    return open
  }
  const waitSample = value => page.waitForFunction(
    expected => document.querySelector('.legacy-capture-desk select[aria-label="样品编号"]')?.value === expected,
    value, { timeout: 15000 })
  const pending = async index => {
    await waitSample(`queue:${queue.items[index].id}`)
    await desk.getByText('待测样号:', { exact: true }).waitFor()
    await desk.locator('.capture-caption-status[data-capture-status="ready_to_capture"]').waitFor({ timeout: 5000 })
    assert.equal(await button('试样摄谱').isEnabled(), true)
  }
  const resume = async (task, completed, reload = true) => {
    const count = writes.length
    const open = await showList(task, completed, reload)
    if (task.id === second.id && reload) await page.screenshot({ path: path.join(output, 'queue-2-of-5.png') })
    await open.click()
    await desk.waitFor()
    if (task.status === 'between_repeats') {
      await waitSample(`task:${task.id}`)
      assert.equal(await desk.getAttribute('data-status'), 'between_repeats')
    } else await pending(completed)
    await desk.locator('.capture-record-table tbody tr[aria-selected=true]')
      .getByText(task.sample_name, { exact: true }).waitFor()
    await waitForSpectrumInk(desk)
    assert.equal(writes.length, count, 'Reopening a queue must not create a task or start the device')
  }
  const post = suffix => page.waitForResponse(response => response.request().method() === 'POST'
    && new URL(response.url()).pathname.endsWith(suffix), { timeout: 10000 })
  const capture = async (index, existing) => {
    const count = writes.length
    const created = existing ? null : post('/queue-sample')
    const started = post('/start')
    await button('试样摄谱').click()
    const task = existing ?? await (await created).json()
    assert.equal(task.sample_name, queue.items[index].pre_name)
    assert.equal(task.name, second.name)
    const result = await started
    assert.equal(result.status(), 200, await result.text())
    assert.equal(new URL(result.url()).pathname, `${tasks}/${task.id}/start`)
    if (!existing && index === 2) {
      await host.locator('.legacy-capture-desk[data-status="between_repeats"]').waitFor({ timeout: 15000 })
    } else if (index < queue.items.length - 1) await pending(index + 1)
    else {
      await page.getByText('已到样品编号表尾部', { exact: true }).first().waitFor({ timeout: 15000 })
      assert.equal(await sample.inputValue(), `task:${task.id}`)
      assert.equal(await button('试样摄谱').isDisabled(), true)
    }
    assert.deepEqual(writes.slice(count).map(url => url.split('/').at(-1)),
      existing ? ['start'] : ['queue-sample', 'start'])
    return call(page, `${tasks}/${task.id}`)
  }
  page.on('request', observe)
  try {
    const grouped = url => url.pathname === tasks && url.searchParams.get('group_by_queue') === 'true'
    await page.route(grouped, route => route.fulfill({ status: 503, json: {
      detail: { code: 'QA_HISTORY_UNAVAILABLE', message: '模拟队列读取失败' }
    } }))
    await page.reload()
    await navigate(page, 'analysis-tests', '样品摄谱', '[data-testid="sample-acquisition-page"]')
    const list = host.locator('.spectroscopy-task-list')
    await list.getByText('读取摄谱任务失败', { exact: true }).waitFor()
    assert.equal(await list.locator('.count-badge').count(), 0)
    assert.equal(await list.getByText('暂无样品摄谱任务').count(), 0)
    await page.unroute(grouped)
    await list.getByRole('button', { name: '重试', exact: true }).click()
    await showList(second, 2, false)
    const search = list.getByLabel('查找摄谱任务')
    await search.fill('A001')
    await search.press('Enter')
    await list.getByRole('button', { name: /^查看队列任务/ }).click()
    await list.locator(`[data-task-id="${first.id}"] .task-open`).click()
    await desk.locator('.capture-record-table tbody tr[aria-selected=true]').getByText('A001', { exact: true }).waitFor()
    assert.equal(await sample.inputValue(), `task:${first.id}`)
    await button('结束').click()
    await list.getByRole('button', { name: '返回任务列表', exact: true }).click()
    await showList(second, 2, false)
    assert.equal(await search.inputValue(), 'A001')
    checks.push('读取失败不显示空队列，重试可恢复，按 A001 搜索后可单独查看首批并返回原搜索结果')
    await resume(second, 2)
    assert.equal(await desk.getByRole('textbox', { name: '重复摄谱' }).inputValue(), '2')
    await page.screenshot({ path: path.join(output, 'queue-resume-A003.png') })
    await button('隐藏摄谱窗口').click()
    await button('返回任务列表').click()
    await resume(second, 2, false)
    assert.deepEqual(writes, [])
    checks.push('两个批次合并为一个未完成队列 2/5，重进恢复 A002 谱图及待测 A003，隐藏窗口再继续可操作且无自动激发')

    const partial = await capture(2)
    assert.equal(partial.completed_repeats, 1)
    const inherited = await call(page, lines(partial.id))
    assert.equal(inherited.inherited_from_sample_id, second.samples[0].id)
    assert.deepEqual(inherited.saved_positions, positions)
    await button('结束').click()
    await resume(partial, 2)
    const third = await capture(2, partial)
    assert.equal(third.completed_repeats, 2)
    assert.equal(third.last_message, '本样号采集完成')
    assert.equal(third.samples[0].result_sha256, partial.samples[0].result_sha256)
    checks.push('A003 继承原批次线位，中途退出后优先完成剩余重复，保留第一次谱图并自动预选 A004')

    await button('结束').click()
    await resume(third, 3)
    const fourth = await capture(3)
    await button('结束').click()
    await resume(fourth, 4)
    const last = await capture(4)
    await button('结束').click()
    await showList(last, 5)
    assert.equal(await host.getByRole('button', { name: '继续摄谱', exact: true }).count(), 0)
    await page.screenshot({ path: path.join(output, 'queue-5-of-5.png') })
    assert.equal(writes.filter(url => url.endsWith('/start')).length, 4)
    assert.deepEqual(await files(), before)
    assert.deepEqual(await readFile(file(first)), original)
    const opened = await call(page, '/api/v1/settings/open-work-file', { purpose: 'full-time', path: file(second) })
    const batch = [second, third, fourth, last]
    assert.deepEqual(opened.task_ids, batch.map(task => task.id))
    assert.deepEqual(opened.sample_ids, batch.flatMap(task => task.samples.map(item => item.id)))
    checks.push('逐次退出重进并手动完成至 5/5，无回卷、无继续入口，首批原文件不变，A002 至 A005 共五次结果追加到同一 CMT')
  } finally {
    page.off('request', observe)
  }
}
