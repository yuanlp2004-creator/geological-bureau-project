import assert from 'node:assert/strict'
import { readFile, readdir } from 'node:fs/promises'
import path from 'node:path'
import { call, navigate } from './contract_browser_support.mjs'

async function openCaptureTask(page, task) {
  await page.reload()
  await navigate(page, 'analysis-tests', '样品摄谱', '[data-testid="sample-acquisition-page"]')
  await page.locator('[data-task-id="' + task.id + '"] .task-open').click()
  const desk = page.locator('.legacy-capture-desk:visible')
  await desk.locator('.capture-record-table tr[aria-selected="true"]').waitFor()
  return desk
}

async function savePositions(page, task) {
  const desk = await openCaptureTask(page, task)
  const select = desk.getByRole('combobox', { name: '选择谱线', exact: true })
  const response = await call(page, '/api/v1/acquisitions/tasks/' + task.id + '/observation-lines?turn_index=0&repeat_index=0')
  const reference = response.lines.find(line => line.reference_baseline)
  const analysis = response.lines.find(line => line.line_type === 'analysis')
  assert.ok(reference && analysis, JSON.stringify(response.lines))
  for (const line of [reference, analysis]) {
    await select.selectOption(line.id, { timeout: 6000 })
    await desk.getByRole('button', { name: '谱线右移一点', exact: true }).click({ timeout: 6000 })
  }
  const save = page.waitForResponse(r => r.url().endsWith('/saved-positions') && r.request().method() === 'PUT')
  await desk.getByRole('button', { name: '保存位置', exact: true }).click()
  const result = await save
  assert.ok(result.ok(), await result.text())
  const { positions } = await result.json()
  assert.equal(positions[reference.id], reference.point_index + 1)
  assert.equal(positions[analysis.id], analysis.point_index + 2)
  return { positions, analysis, sampleId: task.samples[0].id }
}

async function verifyInherited(page, task, saved, checks, output) {
  const desk = await openCaptureTask(page, task)
  const response = await call(page, '/api/v1/acquisitions/tasks/' + task.id + '/observation-lines?turn_index=0&repeat_index=0')
  assert.equal(response.inherited_from_sample_id, saved.sampleId)
  assert.deepEqual(response.saved_positions, saved.positions)
  await desk.getByRole('combobox', { name: '选择谱线', exact: true }).selectOption(saved.analysis.id)
  const title = await desk.getByRole('button', { name: '保存位置', exact: true }).getAttribute('title')
  assert.ok(title.includes('已沿用同批样品记录 ' + saved.sampleId + ' 的校正'), title)
  await desk.locator('[aria-label*="同批沿用位置 ' + (saved.positions[saved.analysis.id] + 1) + '"]').first().waitFor({ state: 'attached', timeout: 6000 })
  await page.screenshot({ path: path.join(output, 'sample-position-inherited.png') })
  checks.push('A2 从历史打开后基线右移一点、分析线再右移一点，A3 继承来源、全部线位、保存按钮提示和分析线标注一致。零基点位 ' + JSON.stringify(saved.positions))
}

async function prepare(page, checks, output) {
  const api = (url, body, method) => call(page, '/api/v1' + url, body, method)
  const method = await api('/methods', { name: '补样验证', conditions: {
    frame_count: 2, dark_frame_count: 0, pre_excitation_seconds: 1, sampling_period_seconds: 1,
    selected_ccds: [0], exposure_mode: 'simple_mean',
    angle_exposures: [{ angle_deg: 0, storage_mode: 'averaged', start_frame: 1, end_frame: 2 }]
  } })
  await api('/methods/' + method.id + '/lines', JSON.parse(await readFile(new URL('fixtures/station17-line.json', import.meta.url), 'utf8')))
  await api('/methods/' + method.id + '/publish', {})
  await api('/methods/current', { method_id: method.id })
  const profile = await api('/devices/profiles', { name: '补样模拟设备' })
  assert.equal(profile.transport, 'simulator')
  await api('/devices/current', { profile_id: profile.id }, 'PUT')
  const queue = await api('/sample-queues', { name: '补样队列', items: ['A1', 'A2', 'A3', 'A4'].map(pre_name => ({ pre_name, repeats: 1 })) })
  await api('/sample-queues/current', { queue_id: queue.id }, 'PUT')
  let task = await api('/acquisitions/sample-sessions', { name: '补样检测' })
  const root = '/acquisitions/tasks/'
  const ids = []
  let saved
  for (const item of queue.items) {
    if (ids.length) task = await api(root + task.id + '/queue-sample', {
      queue_id: queue.id, queue_item_id: item.id, sample_name: item.pre_name, repeat_count: 1
    })
    await api(root + task.id + '/start', {})
    for (let i = 0; i < 12 && task.status !== 'completed'; i++) task = await api(root + task.id + '/step?single_repeat=true', {})
    assert.equal(task.status, 'completed')
    ids.push(task.samples[0].id)
    if (ids.length === 2) saved = await savePositions(page, task)
    if (ids.length === 3) await verifyInherited(page, task, saved, checks, output)
  }
  return { task, ids }
}

export async function checkSampleManagement(page, _fixture, checks, output) {
  await page.setViewportSize({ width: 1240, height: 760 })
  const { task, ids } = await prepare(page, checks, output)
  const [a,b,c,d] = ids
  const directory = (await call(page, '/api/v1/settings/work-directory')).directory
  const files = (await readdir(directory)).filter(file => file.endsWith('.cdt'))
  assert.equal(files.length, 1)
  const batch = path.join(directory, files[0])
  const saved = await readFile(batch)
  const opened = await call(page, '/api/v1/settings/open-work-file', { path: batch, purpose: 'analysis' })
  assert.deepEqual(opened.sample_ids, ids)
  assert.match(opened.file_group, /^session:/)
  const capture = '.spectroscopy-records[data-record-kind="sample"]'
  const analysis = '.analysis-sample-rail'
  const openCapture = () => openCaptureTask(page, task)
  const verify = async (selector, expected) => {
    await page.waitForFunction(({ selector, expected }) => {
      const rows = [...document.querySelectorAll(selector + ' tbody tr[data-capture-sample]')]
      return JSON.stringify(rows.map(row => Number(row.dataset.captureSample))) === JSON.stringify(expected)
    }, { selector, expected }, { timeout: 8000 })
  }
  const post = async action => {
    const pending = page.waitForResponse(r => r.url().endsWith('/api/v1/acquisitions/samples/manage'), { timeout: 8000 })
    await action()
    const response = await pending
    assert.equal(response.status(), 200, await response.text())
    return response.json()
  }
  const row = (selector, id) => page.locator(selector + ' tr[data-capture-sample="' + id + '"]')
  const dragBefore = (selector, source, destination) => post(async () => {
    const from = await row(selector, source).boundingBox()
    const to = await row(selector, destination).boundingBox()
    await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2)
    await page.mouse.down()
    await page.mouse.move(to.x + to.width / 2, to.y + 3, { steps: 10 })
    await page.mouse.up()
  })
  const remove = async (selector, id) => {
    await row(selector, id).locator('td:nth-child(3) button').click()
    await row(selector, id).and(page.locator('[aria-selected="true"]')).waitFor()
    await page.locator(selector).getByRole('button', { name: '删除样品', exact: true }).click()
    return page.getByRole('alertdialog', { name: '删除样品' })
  }
  await openCapture()
  await verify(capture, ids)
  const toggle = id => row(capture, id).locator('button[aria-expanded]')
  const details = page.locator(capture).getByRole('region', { name: '已完成样品含量' })
  const current = page.locator(capture + ' tr[aria-selected=true]')
  const observed = await current.getAttribute('data-capture-sample')
  await toggle(a).click()
  await details.getByText(/A1 · 第 1 次/).waitFor()
  await toggle(c).click()
  await details.getByText(/A3 · 第 1 次/).waitFor()
  assert.equal(await details.count(), 1)
  assert.equal(await toggle(a).getAttribute('aria-expanded'), 'false')
  assert.equal(await current.getAttribute('data-capture-sample'), observed)
  await toggle(c).click()
  assert.equal(await details.count(), 0)
  await dragBefore(capture, c, b)
  await verify(capture, [a,c,b,d])
  await openCapture()
  await verify(capture, [a,c,b,d])
  await page.screenshot({ path: path.join(output, 'sample-order-capture.png') })
  await navigate(page, 'analysis-tests', '谱图查看', '[data-testid="spectrum-viewer-page"]')
  const viewer = page.locator('[data-purpose="spectra"]:visible')
  await viewer.locator(':scope > button').click()
  await viewer.locator('textarea').fill(batch)
  await viewer.getByRole('button', { name: '打开并保存' }).click()
  await viewer.locator('textarea').waitFor({ state: 'hidden' })
  const rows = page.locator(`[data-file-group="${opened.file_group}"] .spectrum-record-row`)
  await rows.nth(3).waitFor({ timeout: 8000 })
  assert.deepEqual(await rows.locator('td:nth-child(2)').allTextContents(), [a,c,b,d].map(String))
  checks.push('单个 CDT 跨四个队列任务，谱图以保存的补样顺序载入四条记录')
  await navigate(page, 'analysis-tests', '样品分析', '.analysis-workbench')
  const control = page.locator('[data-purpose="analysis"]:visible')
  await control.locator(':scope > button').click()
  await control.locator('textarea').fill(batch)
  await control.getByRole('button', { name: '打开并保存' }).click()
  await verify(analysis, [a,c,b,d])
  const initialRun = await page.getByLabel('选择分析批次').inputValue()
  await dragBefore(analysis, d, c)
  await verify(analysis, [a,d,c,b])
  const cancel = await remove(analysis, c)
  await cancel.getByRole('button', { name: '取消', exact: true }).click()
  await verify(analysis, [a,d,c,b])
  const dialog = await remove(analysis, c)
  await page.screenshot({ path: path.join(output, 'sample-delete-analysis.png') })
  await post(() => dialog.getByRole('button', { name: '确认删除' }).click())
  await verify(analysis, [a,d,b])
  const original = await call(page, '/api/v1/analyses/runs/' + initialRun)
  assert.deepEqual(original.samples.map(item => item.acquisition_sample_id), [a,c,b,d])
  await openCapture()
  await verify(capture, [a,d,b])
  await page.locator(capture).getByRole('button', { name: '恢复检测时间顺序' }).click()
  await post(() => page.getByRole('button', { name: '恢复顺序', exact: true }).click())
  await verify(capture, [a,b,d])
  const final = await remove(capture, b)
  await post(() => final.getByRole('button', { name: '确认删除' }).click())
  await verify(capture, [a,d])
  await openCapture()
  await verify(capture, [a,d])
  await navigate(page, 'analysis-tests', '样品分析', '.analysis-workbench')
  await control.locator(':scope > button').click()
  await control.locator('textarea').fill(batch)
  const created = page.waitForResponse(response => response.url().endsWith('/analyses/runs') && response.request().method() === 'POST')
  await control.getByRole('button', { name: '打开并保存' }).click()
  const reopened = await (await created).json()
  assert.deepEqual(reopened.samples.map(sample => sample.acquisition_sample_id), [a,d])
  await verify(analysis, [a,d])
  const penultimate = await remove(analysis, d)
  const singleRun = await post(() => penultimate.getByRole('button', { name: '确认删除' }).click())
  const removeLast = page.locator(analysis).getByRole('button', { name: '删除样品', exact: true })
  await page.waitForFunction(id => document.querySelector('select[aria-label="选择分析批次"]')?.value === String(id), singleRun.run_id)
  // The last row no longer has the drag handle or its data-capture-sample attribute.
  const remaining = await call(page, '/api/v1/analyses/runs/' + singleRun.run_id)
  assert.deepEqual(remaining.samples.map(sample => sample.acquisition_sample_id), [a])
  assert.equal(await page.locator(analysis + ' tbody tr[aria-selected]').count(), 1)
  await removeLast.click()
  const empty = await post(() => page.getByRole('button', { name: '确认删除' }).click())
  assert.equal(empty.run_id, null)
  await page.waitForFunction(() => !document.querySelector('.analysis-sample-rail tbody tr'))
  assert.deepEqual(await readFile(batch), saved)
  checks.push('模拟采集四条样品，双工作台实际鼠标拖放、跨页重开、取消与确认单条删除、时间恢复、历史分析和样品文件保留')
}
