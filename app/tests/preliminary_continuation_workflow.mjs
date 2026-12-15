import assert from 'node:assert/strict'
import { call, navigate } from './contract_browser_support.mjs'

async function checkDispersionStrip(page, desk) {
  const original = page.viewportSize()
  const strip = desk.locator('.legacy-grayscale')
  await strip.waitFor()
  const bounds = () => desk.evaluate(async host => {
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
    const box = selector => host.querySelector(selector).getBoundingClientRect()
    const banner = box('.legacy-spectrum-banner')
    const band = box('.legacy-grayscale')
    const chart = box('.spectrum-plot-stage')
    const view = host.closest('.page-scroll-region').getBoundingClientRect()
    return {
      height: band.height,
      ticksVisible: [...host.querySelectorAll('.legacy-grayscale text')].filter(node => {
        const tick = node.getBoundingClientRect()
        return tick.height > 0 && tick.top >= band.top && tick.bottom <= band.bottom
      }).length === 2,
      visible: banner.top >= view.top - 1 && banner.bottom <= band.top && band.bottom <= view.bottom,
      separate: band.bottom <= chart.top + 1 && chart.height >= 149,
      controls: ['stop', 'finish'].every(key => {
        const button = box('[data-command="' + key + '"]')
        return button.top >= view.top && button.bottom <= view.bottom + 1
      })
    }
  })
  for (const [width, height, expected] of [[1240, 801, 106], [1060, 801, 88], [1240, 800, 48], [1060, 680, 48]]) {
    await page.setViewportSize({ width, height })
    const state = await bounds()
    assert.equal(state.height, expected, JSON.stringify({ width, height, state }))
    assert.ok(state.visible && state.separate && state.ticksVisible, JSON.stringify(state))
  }
  await page.getByRole('button', { name: '展开信息记录', exact: true }).click()
  const handle = page.getByRole('separator', { name: '调整信息记录高度' })
  const box = await handle.boundingBox()
  await page.mouse.move(box.x + box.width / 2, box.y + 2)
  await page.mouse.down()
  await page.mouse.move(box.x + box.width / 2, 80, { steps: 6 })
  await page.mouse.up()
  assert.equal(await handle.getAttribute('aria-valuenow'), '340')
  await desk.evaluate(host => { const view = host.closest('.page-scroll-region'); view.scrollTop = view.scrollHeight })
  await desk.locator('.plot-background').click({ position: { x: 24, y: 15 } })
  const compact = await bounds()
  assert.ok(compact.visible && compact.separate && compact.controls && compact.height === 48 && compact.ticksVisible,
    JSON.stringify(compact))
  await page.getByRole('button', { name: '收起信息记录', exact: true }).click()
  await page.setViewportSize(original)
}

// The caller has selected the two-angle simulator method.
export async function checkPreliminaryContinuation(page, checks) {
  for (const [mode, label, domain, endpoint, condition] of [
    ['dispersion', '色散', 'dispersion', 'capture-sessions', 'condition'],
    ['evaporation-acquisition', '蒸发', 'acquisitions', 'evaporation-sessions', 'excitation_condition']
  ]) {
    const api = `/api/v1/${domain}`
    const options = { name: label + '连拍', frame_count: 2, dark_frame_count: 0, save_conditions: false }
    const task = await call(page, `${api}/${endpoint}`, options)
    await page.reload()
    await navigate(page, 'analysis-tests', label + '摄谱', `[data-testid="${mode}-page"]`)
    await page.getByTestId(mode + '-page').locator(`[data-task-id="${task.id}"] .task-open`).click()
    const desk = page.locator('.legacy-capture-desk:visible')
    const input = desk.getByLabel(label + '谱带名', { exact: true })
    const button = name => page.getByRole('button', { name, exact: true })
    const rows = desk.locator('.capture-record-table strong')
    const writes = []
    const observe = request => {
      const path = new URL(request.url()).pathname
      if (request.method() === 'POST' && (path.startsWith(api) || path.startsWith('/api/v1/devices/'))) writes.push(path)
    }
    const post = suffix => page.waitForResponse(reply => reply.request().method() === 'POST'
      && new URL(reply.url()).pathname.endsWith(suffix), { timeout: 10000 })
    page.on('request', observe)
    try {
      const expected = []
      for (const [index, name] of ['TestA', 'TestB', ''].entries()) {
        await input.fill(name)
        await input.press('Enter')
        assert.ok(await button('试样摄谱').evaluate(el => el === document.activeElement))
        assert.equal(writes.filter(path => path.endsWith('/start')).length, index)
        assert.equal(writes.filter(path => path.endsWith('/next-band')).length, Math.max(0, index - 1))
        const prepared = index ? post('/next-band') : null
        const triggered = post('/start')
        await page.keyboard.press('Alt+i')
        const draft = index ? await (await prepared).json() : task
        assert.equal(draft.status, 'draft')
        assert.equal(draft.capture_turn.turn_index, 0)
        assert.equal(draft.name, task.name)
        assert.equal(draft.frame_count ?? draft.burn_frame_count, 2)
        assert.equal(draft.dark_frame_count, 0)
        const response = await triggered
        assert.equal(response.status(), 200, await response.text())
        assert.equal(new URL(response.url()).pathname, `${api}/tasks/${draft.id}/start`)
        assert.equal(new URL(response.url()).searchParams.get('continuous'), 'true')
        // The first angle can already be complete while the second is still running.
        await desk.locator('[data-command=start]:enabled').waitFor({ timeout: 18000 })
        assert.equal(await input.isEditable(), true)
        assert.equal(await input.inputValue(), '')
        expected.push(name || '未命名')
        assert.deepEqual(await rows.allTextContents(), expected)
        for (const turn of draft.capture_turns) {
          const stored = await call(page, `${api}/tasks/${turn.id}`)
          assert.equal(stored.status, 'completed')
          assert.equal(stored[condition].band_name, name)
        }
      }
      assert.equal(writes.filter(path => path.endsWith('/next-band')).length, 2)
      assert.equal(writes.filter(path => path.endsWith('/start')).length, 3)
      assert.equal(writes.filter(path => path.startsWith('/api/v1/devices/')).length, 0)
      await input.fill('下一条')
      await rows.first().click()
      await rows.first().locator('..').and(desk.locator('[aria-pressed=true]')).waitFor()
      if (mode === 'dispersion') {
        await checkDispersionStrip(page, desk)
        checks.push('色散摄谱按原窗口尺寸规则显示 106、88、48 像素灰谱，最小窗口最大信息栏下点图仍可见谱带、刻度、停止和结束')
      }
      assert.equal(await input.inputValue(), '下一条')
      await button('新一轮摄谱').click()
      const setup = page.getByRole('dialog').last()
      await setup.waitFor()
      assert.deepEqual(await setup.locator('.numeric-input').evaluateAll(els => els.map(el => el.value)), ['1', '1', '2', '0'])
      await button('取消').click()
      assert.equal(await input.inputValue(), '下一条')
      await button('结束').click()
      checks.push(`${label}同组双角连拍三条，Enter 后 Alt+I 手动开始，保留参数与空名，回看旧谱不改变下一条名称`)
    } finally {
      page.off('request', observe)
    }
  }
}
