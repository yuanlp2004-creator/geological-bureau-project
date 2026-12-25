import assert from 'node:assert/strict'
import { waitForSpectrumInk } from './legacy_desk_test_support.mjs'

export async function checkCaptureBatchRecords(page, previous, nextTaskId, writes, checks) {
  const desk = page.locator('.legacy-capture-desk:visible')
  const rows = desk.locator('.capture-record-table tbody tr[aria-selected]')
  const input = desk.getByRole('combobox', { name: '样品编号', exact: true })
  const pending = await input.inputValue()
  const button = name => desk.getByRole('button', { name, exact: true })
  const before = writes.length
  await rows.nth(2).and(desk.locator('tr[aria-selected=true]')).waitFor()
  assert.deepEqual(await rows.evaluateAll(table => table.map(row =>
    [...row.cells].slice(1, 3).map(cell => cell.innerText.trim()))), [
    ['1', 'QA01'], ['2', 'QA01'], ['3', 'S1']
  ])
  for (const index of [0, 1, 2]) {
    const toggle = rows.nth(index).getByRole('button', { name: `记录 ${index + 1} 的样品含量`, exact: true })
    assert.equal(await toggle.getAttribute('aria-expanded'), 'false')
    const response = page.waitForResponse(res =>
      /^\/api\/v1\/analyses\/completed-samples\/\d+\/concentrations$/.test(new URL(res.url()).pathname))
    await toggle.click()
    const result = await response
    assert.equal(result.status(), 200)
    const preview = await result.json()
    assert.equal(new URL(result.url()).pathname, `/api/v1/analyses/completed-samples/${preview.sample_id}/concentrations`)
    assert.equal(preview.task_id, index < 2 ? previous.id : nextTaskId)
    assert.equal(preview.repeat_index, index === 1 ? 1 : 0)
    if (index < 2) assert.equal(preview.sample_id, previous.samples[index].id)
    assert.equal(await toggle.getAttribute('aria-expanded'), 'true')
    assert.equal(await rows.nth(2).getAttribute('aria-selected'), 'true')
    await toggle.click()
    assert.equal(await toggle.getAttribute('aria-expanded'), 'false')
  }
  const bands = sample => page.waitForResponse(response =>
    new URL(response.url()).pathname === `/api/v1/acquisitions/samples/${sample.id}/bands`)
  const lines = page.waitForResponse(response =>
    new URL(response.url()).pathname === `/api/v1/acquisitions/tasks/${previous.id}/observation-lines`)
  const second = bands(previous.samples[1])
  await button('上一谱带').click()
  assert.equal((await lines).status(), 200)
  assert.equal((await second).status(), 200)
  assert.equal(await rows.nth(1).getAttribute('aria-selected'), 'true')
  const first = bands(previous.samples[0])
  await rows.first().locator('button[aria-pressed]').click()
  const saved = await (await first).json()
  assert.deepEqual(saved.map(item => item.mean_sha256), previous.samples[0].bands.map(item => item.mean_sha256))
  await waitForSpectrumInk(desk)
  const exposure = desk.getByRole('textbox', { name: '曝光区间', exact: true })
  const locate = desk.getByRole('textbox', { name: '定位谱线', exact: true })
  assert.equal(await exposure.inputValue(), '1-2')
  const reading = page.waitForResponse(response =>
    new URL(response.url()).pathname === `/api/v1/acquisitions/tasks/${previous.id}/observation-band`)
  await exposure.fill('1-1')
  await exposure.press('Enter')
  const response = await reading
  assert.equal(response.status(), 200)
  const query = new URL(response.url()).searchParams
  assert.equal(query.get('repeat_index'), '0')
  const mean = saved.find(item => item.turn_index === Number(query.get('turn_index')) && item.ccd_index === 0)
  assert.ok(mean.can_adjust_exposure && mean.storage_mode === 'averaged')
  const { points } = await response.json()
  const pixel = points.findIndex((value, index) => Math.abs(value - mean.mean_points[index]) > 1)
  assert.ok(pixel >= 0)
  await locate.fill(`1,${pixel + 1}`)
  await locate.press('Enter')
  const expectIntensity = async value => {
    const readout = desk.locator('.capture-plot-readout').filter({
      hasText: `强度：${value.toLocaleString('zh-CN', { maximumFractionDigits: 1 })}　坐标：${pixel + 1} · CCD 1`
    })
    assert.equal(await readout.getAttribute('title'), String(value))
  }
  await expectIntensity(points[pixel])
  assert.equal(await exposure.inputValue(), '1-1')
  await exposure.fill('')
  await exposure.press('Enter')
  await expectIntensity(mean.mean_points[pixel])
  assert.equal(await exposure.inputValue(), '1-2')
  checks.push('回看上一任务的首次重复，均值样品从 1–2 改为 1–1，锁定点读数匹配重算区间，清空后还原已存均值')
  assert.equal(await button('上一谱带').isDisabled(), true)
  assert.equal(await input.inputValue(), pending)
  await button('锁定谱带记录').click()
  assert.equal(await button('下一谱带').isDisabled(), true)
  await button('解锁谱带记录').click()
  const range = () => desk.locator('canvas.spectrum-canvas').evaluate(el =>
    [el.dataset.xStart, el.dataset.xEnd, el.dataset.yStart, el.dataset.yEnd].map(Number))
  await button('适合图像').click()
  await button('横向放大').click()
  await button('纵向放大').click()
  const zoomed = await range()
  assert.ok(zoomed[0] > 1 && zoomed[1] < mean.mean_points.length)
  const nextBands = bands(previous.samples[1])
  await button('下一谱带').click()
  const next = (await (await nextBands).json()).find(item => item.turn_index === mean.turn_index && item.ccd_index === 0)
  await waitForSpectrumInk(desk)
  const nextRange = await range()
  assert.deepEqual(nextRange.slice(0, 2), zoomed.slice(0, 2))
  assert.equal(nextRange[3] - nextRange[2], (Math.max(1, ...next.mean_points) - Math.min(0, ...next.mean_points)) / 2)
  await button('打印谱图').click()
  const print = page.getByRole('dialog', { name: '打印 CCD 图像', exact: true })
  await print.getByLabel('打印比例', { exact: true }).selectOption('ccd_10x')
  await print.getByRole('button', { name: '取消', exact: true }).click()
  await print.waitFor({ state: 'hidden' })
  assert.deepEqual(await range(), nextRange)
  checks.push('切换谱带保留横向位置与纵向倍数，关闭 CCD 打印对话框不改变视野')
  await button('下一谱带').click()
  assert.equal(await rows.last().getAttribute('aria-selected'), 'true')
  await rows.first().locator('td').nth(1).click()
  assert.equal(await rows.first().getAttribute('aria-selected'), 'true')
  await desk.getByRole('button', { name: /17°.*已采/ }).click()
  await waitForSpectrumInk(desk)
  assert.equal(await input.inputValue(), pending)
  assert.equal(await button('试样摄谱').isEnabled(), true)
  assert.equal(await button('试样摄谱').getAttribute('title'), '试样摄谱')
  assert.equal(writes.length, before)
  checks.push('逐条展开含量匹配所属任务与重复次数且不切换选中样品，跨样回看从所属任务读谱带和谱线，记录锁与末角查看均不改变待测样号')
}
