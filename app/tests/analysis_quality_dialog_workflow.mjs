import assert from 'node:assert/strict'
import { call, navigate } from './contract_browser_support.mjs'
import { waitForSpectrumInk } from './legacy_desk_test_support.mjs'

export async function checkAnalysisQualityDialog(page, checks, fixture) {
  const host = page.locator('.analysis-page')
  if (!await host.isVisible()) await navigate(page, 'analysis-tests', '样品分析', '.analysis-page')
  const picker = page.getByRole('dialog', { name: '选择谱图', exact: true })
  if (await picker.isVisible()) await picker.getByRole('button', { name: '关闭选择谱图' }).click()

  const endpoint = `/api/v1/analyses/runs/${fixture.qc_run_id}`
  const batch = host.getByLabel('选择分析批次')
  await batch.selectOption(String(fixture.qc_run_id))
  const plot = host.locator('.analysis-desk-spectrum')
  await waitForSpectrumInk(plot)
  const original = await call(page, endpoint)
  const initial = original.quality.latest_snapshot
  assert.equal(initial.publishable, false)
  assert.deepEqual(initial.groups.map(group => group.members.map(member => member.value)),
    [[980, 480, 480], [480, 480, 1480]])

  await plot.locator('svg.spectrum-plot > .plot-background').click({ button: 'right', position: { x: 10, y: 35 } })
  await page.getByRole('menu', { name: '谱图菜单', exact: true }).getByRole('menuitem', { name: '分析操作', exact: true }).click()
  await page.getByRole('menuitem', { name: '曲线与分析结果', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '数据检查', exact: true })
  const button = name => dialog.getByRole('button', { name, exact: true })
  const table = name => dialog.getByRole('table', { name: name + '重复测量明细', exact: true })
  const fit = host.getByRole('button', { name: '重新拟合', exact: true })
  await table('QC01').waitFor()
  assert.equal(await table('QC01').locator('tbody tr').count(), 3)
  await page.keyboard.press('Escape')
  await dialog.waitFor({ state: 'hidden' })
  assert.ok(await fit.isDisabled())
  assert.ok(await host.getByRole('button', { name: '下一谱线', exact: true }).isDisabled())
  assert.equal((await call(page, endpoint)).quality.latest_snapshot.id, initial.id)
  await host.getByRole('button', { name: /数据检查.*2 组待复核/ }).click()
  await table('QC01').waitFor()
  checks.push('两组 Cu 强度超差时自动弹出数据检查，Esc 保留原快照，重新打开前不可拟合或确认谱线')

  let latest = initial
  async function save(click, path = 'decisions') {
    const pending = page.waitForResponse(reply => reply.url().endsWith(`${endpoint}/quality/${path}`)
      && reply.request().method() === 'POST')
    await click()
    const response = await pending
    assert.ok(response.ok(), await response.text())
    if (path === 'decisions') {
      const body = response.request().postDataJSON()
      if (body.action === 'accept') assert.equal(body.qc_snapshot_id, latest.id)
    }
    const run = await response.json()
    assert.equal(run.result_sha256, original.result_sha256)
    latest = run.quality.latest_snapshot
    return latest
  }
  const excluded = await save(() => button('剔除').click())
  assert.equal(excluded.groups[0].statistics.mean, 480)
  assert.equal(excluded.groups[0].statistics.effective_count, 2)
  assert.deepEqual(excluded.groups[0].warnings, [])
  await table('QC01').getByText('已剔除', { exact: true }).waitFor()
  await button('确定').waitFor()
  const restored = await save(() => button('恢复').click())
  assert.deepEqual(restored.groups[0].statistics, initial.groups[0].statistics)
  assert.deepEqual(restored.groups[0].warnings, initial.groups[0].warnings)
  const reviewed = await save(() => button('重新统计').click(), 'recalculate')
  assert.ok(reviewed.id > restored.id)
  const accepted = await save(() => button('接受提示').click())
  assert.equal(accepted.publishable, false)
  assert.deepEqual(accepted.groups.map(group => group.warning_accepted), [true, false])
  await table('QC02').waitFor()
  const resolved = await save(() => table('QC02').locator('tbody tr').last().dblclick())
  assert.equal(resolved.publishable, true)
  assert.equal(resolved.groups[1].statistics.mean, 480)
  await button('确定').click()
  await dialog.waitFor({ state: 'hidden' })
  assert.ok(await fit.isEnabled())
  const saved = await call(page, endpoint)
  assert.equal(saved.quality.latest_snapshot.id, resolved.id)
  assert.deepEqual(saved.quality.decisions.map(item => [item.sample_group_position, item.action]),
    [[0, 'exclude'], [0, 'restore'], [0, 'accept'], [1, 'exclude']])
  assert.ok(saved.quality.decisions.every(item => item.actor_user_id && item.reason && item.line_id === fixture.line_id))
  await host.locator('.analysis-inline-review-header').getByRole('button', { name: '关闭', exact: true }).click()
  checks.push('逐组剔除、恢复、重新统计与接受后可拟合，双击剔除保留确认机会，原测量哈希不变且四次决策可追溯')
}
