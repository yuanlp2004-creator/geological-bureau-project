import { readFile } from 'node:fs/promises'
import path from 'node:path'
import { runReplay } from '../../2026-12-03-seven-same-file/curves-viewer/replay/browser-support.mjs'
import { prepareContinuousCaptureMethod } from '../../../../../../app/tests/continuous_capture_workflow.mjs'

await runReplay('摄谱界面.json', async ({ page, evidence, step, assert, call, navigate, button, label, sha, waitForSpectrumInk }) => {
  await prepareContinuousCaptureMethod(page, 'full_interval')
  await page.setViewportSize({ width: 1440, height: 900 })
  const recordUrl = '/api/v1/acquisitions/sample-sessions'
  const createNumber = '双角原任务'
  const queue = await call(page, '/api/v1/sample-queues', { name:'回放队列', items:[{ pre_name:'A1', repeats:1 }] })
  await call(page, '/api/v1/sample-queues/current', { queue_id:queue.id }, 'PUT')
  const initial = await call(page, recordUrl, { name:createNumber })

  async function desk(mode, menu, id) {
    await page.reload()
    await navigate(page, 'analysis-tests', menu, `[data-testid="${mode}-page"]`)
    const host = page.getByTestId(`${mode}-page`)
    if (id !== undefined) await host.locator(`[data-task-id="${id}"] .task-open`).click()
    return host
  }

  async function capture(host, name) {
    const pending = page.waitForResponse(response => /\/tasks\/\d+\/start$/.test(new URL(response.url()).pathname))
    await button(host, '试样摄谱').click()
    const response = await pending
    assert.ok(response.ok(), await response.text())
    if (name !== undefined) assert.equal(new URL(response.url()).searchParams.get('band_name'), name)
    await host.getByRole('navigation', { name:'转角摄谱页面' }).getByRole('button', { name:/17°.*(完成|已采)/ }).waitFor({ timeout:15000 })
    await host.getByRole('navigation', { name:'转角摄谱页面' }).getByRole('button', { name:/17°/ }).click()
    await host.getByRole('img', { name:'灰度谱带', exact:true }).waitFor()
    await waitForSpectrumInk(host)
    await page.waitForFunction(() => document.querySelector('.legacy-capture-desk svg.legacy-grayscale rect[data-intensity]'))
  }

  async function print(host, name) {
    await button(host, '横向放大').click()
    const reply = page.waitForResponse(response => response.url().endsWith('/print-pdf'))
    const download = page.waitForEvent('download')
    await button(host, '打印谱图').click()
    const response = await reply
    assert.ok(response.ok(), await response.text())
    const packet = await response.body()
    const target = path.join(evidence, name)
    await (await download).saveAs(target)
    const points = Number(response.headers()['x-visible-point-count'])
    assert.equal(points, 1024)
    assert.equal(sha(await readFile(target)), sha(packet))
    return { pdf: name, points, file_sha256: sha(packet), payload:response.request().postDataJSON() }
  }

  for (const [mode, menu, domain, endpoint, bandName] of [
    ['dispersion', '色散摄谱', 'dispersion', 'capture-sessions', '回放 W01'],
    ['evaporation-acquisition', '蒸发摄谱', 'acquisitions', 'evaporation-sessions', ''],
  ]) {
    await step(menu, async () => {
      const draft = await call(page, `/api/v1/${domain}/${endpoint}`, { name:menu + '任务', frame_count:2, dark_frame_count:1 })
      const host = await desk(mode, menu, draft.id)
      const name = label(host, menu.slice(0,2) + '谱带名')
      assert.equal(await name.inputValue(), '')
      await name.fill(bandName || '临时输入')
      if (!bandName) await name.clear()
      await capture(host, bandName)
      assert.equal(await name.inputValue(), bandName)
      assert.equal(await name.evaluate(node => node.readOnly), true)
      const receipt = await print(host, menu + '.pdf')
      await host.screenshot({ path:path.join(evidence, menu + '.png') })
      await button(page, '新一轮摄谱').click()
      await page.getByRole('dialog', { name:menu === '色散摄谱' ? '色散曲线摄谱' : '蒸发曲线摄谱' }).waitFor()
      return { ...receipt, storedBandName:bandName, nextRoundAction:true }
    })
  }

  await step('同编号确认与样品摄谱缩放打印', async () => {
    const host = await desk('sample-acquisition', '样品摄谱')
    await button(page, '新建任务').click()
    const dialog = page.getByRole('dialog', { name:'样品摄谱', exact:true })
    await label(dialog, '样品摄谱编号').fill(createNumber)
    await button(dialog, '确定').click()
    const confirm = page.getByRole('alertdialog', { name:'摄谱编号已存在' })
    await button(confirm, '返回').click()
    assert.equal((await call(page, '/api/v1/acquisitions/tasks?task_kind=sample')).length, 1)
    await button(dialog, '确定').click()
    await button(confirm, '创建独立任务').click()
    await host.getByLabel('摄谱控制').waitFor()
    const tasks = await call(page, '/api/v1/acquisitions/tasks?task_kind=sample')
    assert.equal(tasks.length, 2)
    assert.equal(tasks.find(task => task.id === initial.id).status, 'draft')
    const fresh = tasks.find(task => task.id !== initial.id)
    await capture(host)
    const saved = await call(page, `/api/v1/acquisitions/tasks/${fresh.id}`)
    const physicalOne = saved.samples[0].bands.findIndex(item => item.ccd_index === 0 && item.turn_index === 1)
    assert.ok(physicalOne > 0)
    const interval = label(host, '曝光区间')
    const observed = page.waitForResponse(response => {
      const view = new URL(response.url())
      return view.pathname.endsWith('/observation-band') && view.searchParams.get('start') === '2'
    })
    await interval.fill('2-2')
    await interval.press('Enter')
    const freshView = await observed
    assert.ok(freshView.ok(), await freshView.text())
    assert.equal((await freshView.json()).points.length, 2048)
    const receipt = await print(host, '样品摄谱.pdf')
    assert.equal(receipt.payload.ccd, physicalOne)
    assert.equal(receipt.payload.visible_x_axis, 'point_index')
    assert.deepEqual([receipt.payload.exposure_start, receipt.payload.exposure_end], [2, 2])
    await host.screenshot({ path:path.join(evidence, '样品摄谱.png') })
    return { ...receipt, selectedAngle:17, physicalCcd:1, duplicateCanceled:true, duplicateConfirmed:true }
  })
})
