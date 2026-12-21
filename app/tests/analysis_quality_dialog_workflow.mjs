import assert from 'node:assert/strict'
import { call, navigate } from './contract_browser_support.mjs'
import { waitForSpectrumInk } from './legacy_desk_test_support.mjs'
import { checkAnalysisHistory } from './analysis_measured_history_workflow.mjs'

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

  const showResults = host.getByRole('button', { name: '显示结果', exact: true })
  const fitUrl = url => url.pathname === `${endpoint}/curves/${fixture.line_id}/fit`
  let initialAttempts = 0
  await page.route(fitUrl, route => {
    if (!route.request().postDataJSON()?.initial_only) return route.continue()
    initialAttempts++
    return route.fulfill({ status: 409, json: {
      detail: { code: 'analysis_curve_initial_conflict', message: '初始标准曲线生成失败，请重试' },
    } })
  })
  await showResults.click()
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
  assert.equal(initialAttempts, 0)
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
  const fitError = host.getByRole('alert').filter({ hasText: '初始标准曲线生成失败，请重试' })
  await fitError.waitFor()
  assert.equal(initialAttempts, 1)
  assert.ok(await fit.isEnabled())
  const saved = await call(page, endpoint)
  assert.equal(saved.quality.latest_snapshot.id, resolved.id)
  assert.deepEqual(saved.quality.decisions.map(item => [item.sample_group_position, item.action]),
    [[0, 'exclude'], [0, 'restore'], [0, 'accept'], [1, 'exclude']])
  assert.ok(saved.quality.decisions.every(item => item.actor_user_id && item.reason && item.line_id === fixture.line_id))
  const closeReview = () => host.locator('.analysis-inline-review-header').getByRole('button', { name: '关闭', exact: true }).click()
  await closeReview()
  await showResults.click()
  await fitError.waitFor()
  assert.equal(initialAttempts, 1)
  const manualResponse = page.waitForResponse(reply => fitUrl(new URL(reply.url()))
    && reply.request().postDataJSON()?.initial_only !== true)
  await fit.click()
  const manuallyFitted = await manualResponse
  assert.ok(manuallyFitted.ok(), await manuallyFitted.text())
  await fitError.waitFor({ state: 'hidden' })
  assert.equal(await dialog.isVisible(), false)
  await host.getByRole('button', { name: '数据检查', exact: true }).click()
  await table('QC02').waitFor()
  const groupPicker = dialog.getByLabel('复核分析号')
  await groupPicker.selectOption('0')
  await table('QC01').waitFor()
  await dialog.getByText(/已接受提示/).waitFor()
  await groupPicker.selectOption('1')
  await table('QC02').getByText('已剔除', { exact: true }).waitFor()
  const reopened = await save(() => button('恢复').click())
  assert.equal(reopened.publishable, false)
  assert.deepEqual(reopened.groups[1].statistics, initial.groups[1].statistics)
  assert.ok(await fit.isDisabled())
  await table('QC02').locator('tbody tr').last().click()
  const reviewedAgain = await save(() => button('剔除').click())
  assert.equal(reviewedAgain.publishable, true)
  await button('确定').click()
  await dialog.waitFor({ state: 'hidden' })
  await page.waitForFunction(() => document.querySelector('.analysis-inline-review-header button:enabled'))
  await closeReview()
  await page.unroute(fitUrl)
  checks.push('确认后再次打开数据检查，可切换已接受组和已剔除组，恢复后重新执行质控')
  checks.push('质控放行前禁止拟合，自动拟合失败可手动重试，原测量哈希与质控决定保留')
  await checkAnalysisHistory(page, checks, fixture)
}
