import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import path from 'node:path'
import { call, navigate, setWorkspaceTheme, openMethodLines } from './contract_browser_support.mjs'
import { openViewerFiles } from './legacy_desk_test_support.mjs'

// This workflow creates records only in the browser runner's temporary simulator database.
export async function checkTurnReplay(page, checks, output) {
  const profiles = await call(page, '/api/v1/devices/profiles')
  const simulator = profiles.find(item => item.transport === 'simulator')
  assert.ok(simulator)
  await call(page, '/api/v1/devices/current', { profile_id: simulator.id }, 'PUT')
  const method = await call(page, '/api/v1/methods', { name: '双角回看', conditions: {
    selected_ccds: [0], exposure_mode: 'simple_mean', frame_count: 2, dark_frame_count: 0,
    pre_excitation_seconds: 1, sampling_period_seconds: 1,
    angle_exposures: [{ angle_deg: 4, storage_mode: 'averaged', start_frame: 1, end_frame: 2 }],
  } })
  const url = '/api/v1/methods/' + method.id
  const line = JSON.parse(await readFile(new URL('./fixtures/station17-line.json', import.meta.url), 'utf8'))
  const added = await call(page, url + '/lines', line)
  await call(page, url + '/publish', {})
  await call(page, '/api/v1/methods/current', { method_id: method.id })
  await page.reload()
  await page.setViewportSize({ width: 1440, height: 900 })
  const entry = (await call(page, '/api/v1/capabilities')).capabilities.flatMap(m => m.navigation_entries ?? [])
    .find(item => item.key === 'methods.lifecycle')
  await navigate(page, entry.group, entry.label, '.methods-page')
  const host = page.locator('.methods-page')
  const field = name => host.getByLabel(name, { exact: true })
  const button = name => host.getByRole('button', { name, exact: true })
  const save = async status => {
    const pending = page.waitForResponse(r => r.request().method() === 'POST' && r.url().endsWith(url + '/save'))
    await button('保存').click()
    const response = await pending
    assert.equal(response.status(), status, await response.text())
    return response.json()
  }
  await field('选择编辑方法').selectOption(String(method.id))
  await button('添加角度').click()
  const angle = field('第2项转角')
  await angle.fill('17')
  await angle.blur()
  await field('第2项存储方式').selectOption('full_interval')
  await save(422)
  await host.locator('.method-turn-ccds[aria-invalid=true]').first().waitFor()
  for (const index of [1, 2]) {
    await field('第' + index + '项 CCD 1').check()
    await field('第' + index + '项色散标定').selectOption({ index: 1 })
  }
  await save(422)
  const selectors = host.locator('.method-turn-lines select')
  await selectors.nth(0).selectOption('0')
  await selectors.nth(1).selectOption('1')
  const saved = await save(200)
  const turns = saved.version.conditions.angle_exposures
  assert.deepEqual(turns.map(t => t.line_ids), [['reference-baseline'], [added.changed_line_id]])
  assert.deepEqual(turns.map(t => t.ccd_indices), [[0], [0]])
  await angle.fill('18')
  await angle.blur()
  assert.equal(await field('第2项色散标定').inputValue(), '')
  await angle.fill('17')
  await angle.blur()
  assert.equal(await selectors.nth(1).inputValue(), '1')
  assert.ok(await field('第2项 CCD 1').isChecked())
  assert.deepEqual((await save(200)).version.conditions.angle_exposures, turns)
  await host.locator('.method-angle-selection').scrollIntoViewIfNeeded()
  await page.screenshot({ path: path.join(output, 'turn-method.png') })
  await page.setViewportSize({ width: 1060, height: 680 })
  await setWorkspaceTheme(page, 'dark')
  await host.locator('.method-angle-selection').scrollIntoViewIfNeeded()
  assert.deepEqual(await host.locator('.method-angle-selection, .method-angle-entry, .method-turn-lines')
    .evaluateAll(nodes => nodes.filter(n => n.scrollWidth > n.clientWidth + 1).map(n => n.className)), [])
  await page.screenshot({ path: path.join(output, 'turn-method-small.png') })
  await setWorkspaceTheme(page, 'light')
  await page.setViewportSize({ width: 1440, height: 900 })
  checks.push('从单角配置双角，漏配和重叠拦截，角度改回后原映射完整')

  const queue = await call(page, '/api/v1/sample-queues', { name: '双角队列', items: [{ pre_name: 'QA01', repeats: 1 }] })
  await call(page, '/api/v1/sample-queues/current', { queue_id: queue.id }, 'PUT')
  const task = await call(page, '/api/v1/acquisitions/sample-sessions', { name: '双角样品' })
  const base = '/api/v1/acquisitions/tasks/' + task.id
  let state = await call(page, base + '/start', {})
  for (let i = 0; i < 40 && state.status !== 'completed'; i++) state = await call(page, base + '/step', {})
  assert.equal(state.status, 'completed')
  const sampleId = 'sample:' + state.samples[0].id
  await page.reload()
  await navigate(page, 'analysis-tests', '样品摄谱', '[data-testid="sample-acquisition-page"]')
  await page.locator('[data-task-id="' + task.id + '"]').getByRole('button', { name: '打开工作台', exact: true }).click()
  await page.getByRole('button', { name: '查看谱图', exact: true }).click()
  const viewer = page.getByTestId('spectrum-viewer-page')
  const picker = viewer.getByLabel('选择CCD', { exact: true })
  await picker.locator('option').nth(1).waitFor({ state: 'attached' })
  const options = await picker.locator('option').allTextContents()
  assert.equal(options.length, 2)
  for (const degree of [4, 17, 4]) {
    const slot = options.findIndex(text => text.includes(degree + '°'))
    assert.ok(slot >= 0)
    await picker.selectOption(String(slot))
    await viewer.getByText('转角 [' + degree + '°]', { exact: false }).first().waitFor()
    await viewer.getByRole('heading', { name: degree === 4 ? '均值样品' : '全时样品', exact: true }).waitFor()
    const ids = viewer.getByLabel('选择谱线', { exact: true }).locator('option')
    await ids.nth(1).waitFor({ state: 'attached' })
    assert.equal(await ids.count(), 2)
    assert.equal(await ids.nth(1).getAttribute('value'), degree === 4 ? 'reference-baseline' : added.changed_line_id)
    await viewer.locator('canvas[data-curve-ids~="' + sampleId + '"]').first().waitFor()
    assert.equal(await viewer.getByText('曝光区间:', { exact: false }).isVisible(), degree === 17)
  }
  await page.screenshot({ path: path.join(output, 'turn-replay.png') })
  checks.push('双角样品采集后切角往返，两条曲线、谱线和曝光控件逐角对应')
  const dialog = await openViewerFiles(viewer)
  await dialog.getByLabel('检索转角').fill('17')
  await viewer.getByText('转角 [17°]', { exact: false }).first().waitFor()
  assert.equal(await dialog.getByLabel('当前谱文件').inputValue(), 'task:' + task.id)
  await dialog.getByRole('button', { name: '关闭选择谱文件' }).click()
  assert.equal(await picker.inputValue(), String(options.findIndex(text => text.includes('17°'))))
  checks.push('按角度检索命中同一 CCD 上的另一条谱带')

  await openMethodLines(page, method.id)
  await host.getByRole('button', { name: '增加谱线', exact: true }).click()
  const editor = host.locator('.spectral-editor-surface')
  const wave = editor.locator('label.field').filter({ has: page.getByText('理论波长 (nm)', { exact: true }) }).locator('input')
  await wave.fill('255')
  await wave.blur()
  const create = page.locator('.spectral-actions').getByRole('button', { name: '确定', exact: true })
  assert.ok(await create.isDisabled())
  await editor.getByLabel('新增谱线归属转角').selectOption('17')
  await editor.locator('.detectability-card.detectable').filter({ hasText: '(17°)' }).waitFor()
  assert.ok(await create.isEnabled())
  checks.push('新增谱线须指定归属，检测按指定角度执行')
  await page.reload()
}
