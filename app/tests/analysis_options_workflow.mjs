import assert from 'node:assert/strict'
import { calibrateOperatorDesk, call, navigate } from './contract_browser_support.mjs'
import { waitForSpectrumInk } from './legacy_desk_test_support.mjs'

export async function checkAnalysisOptions(page, checks, fixture) {
  const optionsPath = '/api/v1/analyses/options'
  await call(page, '/api/v1/methods/current', { method_id: fixture.method_id })
  await page.reload()
  await page.getByTestId('workspace').waitFor()
  const options = await call(page, optionsPath)
  const source = options.samples.find(item => item.id === fixture.sample_id)
  assert.ok(source)
  await call(page, '/api/v1/analyses/intensity-output/defaults', {
    save_intensity: false, print_intensity: false, print_to_text: true, save_positions: false,
  }, 'PUT')
  const optionsUrl = url => url.pathname === optionsPath
  let requests = 0
  let holdNext = null
  let releaseHeld
  function holdOptions() {
    holdNext = new Promise(resolve => { releaseHeld = resolve })
    return page.waitForRequest(request => optionsUrl(new URL(request.url())))
  }
  const routeOptions = async route => {
    requests++
    const held = holdNext
    holdNext = null
    if (held) {
      await held
      await route.fulfill({ status: 422, json: { detail: '第一次读取候选失败' } })
    } else {
      await route.continue()
    }
  }
  const goAnalysis = () => navigate(page, 'analysis-tests', '样品分析', '.analysis-page')
  const host = page.locator('.analysis-page')
  const plot = host.locator('.analysis-desk-spectrum')
  const setup = page.getByRole('dialog', { name: '分析设置', exact: true })
  const form = setup.locator('.analysis-create')
  async function action(name) {
    await waitForSpectrumInk(plot)
    await plot.locator('svg.spectrum-plot > .plot-background').click({ button: 'right', position: { x: 10, y: 35 } })
    await page.getByRole('menu', { name: '谱图菜单', exact: true }).getByRole('menuitem', { name: '分析操作', exact: true }).click()
    await page.getByRole('menuitem', { name, exact: true }).click()
  }
  async function showCreateForm() {
    const disclosure = setup.getByRole('button', { name: '建立分析运行', exact: true })
    if (await disclosure.getAttribute('aria-expanded') === 'false') await disclosure.click()
  }

  await page.route(optionsUrl, routeOptions)
  try {
    await goAnalysis()
    const batch = host.getByLabel('选择分析批次')
    await batch.locator(`option[value="${fixture.grouped_run_id}"]`).waitFor({ state: 'attached' })
    if (await batch.inputValue() !== String(fixture.grouped_run_id)) await batch.selectOption(String(fixture.grouped_run_id))
    const rows = host.locator('.analysis-sample-rail tbody tr')
    await page.waitForFunction(() => [...document.querySelectorAll('.analysis-sample-rail tbody tr')]
      .map(row => row.lastElementChild?.textContent).join(',') === '1,1,2,2')
    assert.deepEqual(await rows.evaluateAll(items => items.map(row => row.dataset.sampleRole)),
      ['control', 'control', 'standard', 'standard'])
    assert.equal(requests, 0, 'the second task is correctly grouped and classified before opening any of its spectra')
    checks.push('真实双任务同名重复草稿在首屏显示 1、1、2、2，管理样和标准样角色正确，未读取候选')
    await batch.selectOption(String(fixture.run_id))
    await waitForSpectrumInk(plot)
    assert.equal(await host.getByLabel('选择分析批次').inputValue(), String(fixture.run_id))
    await action('曲线与分析结果')
    await host.getByRole('heading', { name: '标准曲线', exact: true }).waitFor()
    assert.equal(requests, 0, 'opening existing analysis and curves does not read candidates')
    await host.locator('.analysis-inline-review-header').getByRole('button', { name: '关闭', exact: true }).click()
    checks.push('已有分析批次、谱图和标准曲线正常显示，全程无分析候选请求')

    const groupedDetailsUrl = '**/api/v1/analyses/runs/' + fixture.grouped_run_id
    let releaseDetails
    const detailsGate = new Promise(resolve => { releaseDetails = resolve })
    const holdDetails = async route => {
      await detailsGate
      await route.continue()
    }
    await page.route(groupedDetailsUrl, holdDetails)
    try {
      const started = page.waitForRequest(groupedDetailsUrl)
      await batch.selectOption(String(fixture.grouped_run_id))
      await started
      await host.getByRole('button', { name: '关闭样品分析', exact: true }).click()
      assert.equal(await batch.inputValue(), '')
      const reply = page.waitForResponse(groupedDetailsUrl)
      releaseDetails()
      await (await reply).finished()
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
      assert.equal(await batch.inputValue(), '', 'late detail cannot reopen a closed analysis run')
    } finally {
      releaseDetails()
      await page.unroute(groupedDetailsUrl, holdDetails)
    }
    await batch.selectOption(String(fixture.run_id))
    await waitForSpectrumInk(plot)
    checks.push('closing a batch discards its late response and leaves another batch selectable')

    const firstRequest = holdOptions()
    await action('建立分析运行')
    await firstRequest
    await showCreateForm()
    await setup.getByRole('status').filter({ hasText: '正在读取分析选项' }).waitFor()
    assert.equal(requests, 1, 'opening the disclosed form joins the pending setup request')
    releaseHeld()
    const error = setup.getByRole('alert').filter({ hasText: '第一次读取候选失败' })
    await error.getByRole('button', { name: '重新读取分析选项' }).click()
    await form.getByLabel('批次名称').fill('候选按需读取验证')
    const sample = form.locator('.analysis-sample-groups label').filter({ hasText: source.sample_name }).first()
    await sample.locator('input').check()
    await form.getByLabel('计算模式').selectOption('legacy_2_0_2')
    await form.getByRole('checkbox', { name: /逐谱线慢进/ }).uncheck()
    assert.equal(requests, 2)

    await setup.getByRole('button', { name: '关闭分析设置' }).click()
    await action('建立分析运行')
    await showCreateForm()
    assert.equal(await form.getByLabel('批次名称').inputValue(), '候选按需读取验证')
    assert.ok(await sample.locator('input').isChecked())
    const createdResponse = page.waitForResponse(item => item.url().endsWith('/api/v1/analyses/runs') && item.request().method() === 'POST')
    await form.getByRole('button', { name: '建立并锁定输入' }).click()
    const response = await createdResponse
    assert.equal(response.status(), 201, await response.text())
    const created = await response.json()
    assert.equal(created.samples[0].acquisition_sample_id, source.id)
    assert.equal(created.slow_mode, false)
    assert.equal(requests, 3, 'reopening setup refreshes candidates without replacing the draft')
    checks.push('分析设置按需加载、候选失败可直接重试，重开设置保留草稿并用实际接口创建批次')

    await page.reload()
    await page.getByTestId('workspace').waitFor()
    await goAnalysis()
    await batch.locator(`option[value="${created.id}"]`).waitFor({ state: 'attached' })
    await host.getByRole('button', { name: '开始测量', exact: true }).waitFor()
    if (await batch.inputValue() !== String(created.id)) await batch.selectOption(String(created.id))
    assert.equal(requests, 3, 'opening a previously created draft does not load options')
    await calibrateOperatorDesk(page, host)
    await host.getByRole('button', { name: '开始测量', exact: true }).click()
    const calculation = page.getByRole('dialog', { name: '分析计算', exact: true })
    await calculation.waitFor()
    assert.equal(requests, 4, 'measurement loads the preferences and output defaults when needed')
    assert.equal(await calculation.getByRole('checkbox', { name: '保存强度', exact: true }).isChecked(), false)
    const printToText = calculation.getByRole('checkbox', { name: '打印到文本', exact: true })
    assert.equal(await printToText.isChecked(), true)
    await printToText.uncheck()
    await calculation.getByRole('button', { name: '确定', exact: true }).click()
    await host.getByRole('heading', { name: '标准曲线', exact: true }).waitFor()
    assert.equal((await call(page, `/api/v1/analyses/runs/${created.id}`)).status, 'completed')
    checks.push('已有草稿独立打开，测量按需读取设置，分析计算显示保存的默认值并确认进入标准曲线')

    await host.locator('.analysis-inline-review-header').getByRole('button', { name: '关闭', exact: true }).click()
    const leavingRequest = holdOptions()
    await action('建立分析运行')
    await leavingRequest
    assert.equal(requests, 5)
    // Change the workbench route while the settings dialog owns focus.
    await page.locator('[data-navigation-group="workspace"]').evaluate(button => button.click())
    await host.waitFor({ state: 'hidden' })
    const trigger = page.locator('[data-navigation-group="analysis-tests"]')
    await trigger.focus()
    await trigger.press('ArrowRight')
    await page.getByRole('menuitem', { name: '样品分析' }).click()
    await setup.waitFor()
    await showCreateForm()
    await form.getByLabel('批次名称').waitFor()
    assert.equal(requests, 6, 'restored settings need their own candidates')
    const obsoleteResponse = page.waitForResponse(item => optionsUrl(new URL(item.url())) && item.status() === 422)
    releaseHeld()
    await obsoleteResponse
    assert.equal(await setup.getByRole('alert').count(), 0)
    assert.equal(await form.getByLabel('批次名称').isVisible(), true)
    await setup.getByRole('button', { name: '关闭分析设置' }).click()
    checks.push('离开再返回可恢复分析设置，前次访问迟到的候选失败不覆盖当前状态')

    const capabilitiesUrl = '**/api/v1/capabilities'
    const runsUrl = '**/api/v1/analyses/runs'
    const capabilities = await call(page, '/api/v1/capabilities')
    const analysisEntry = capabilities.capabilities.flatMap(item => item.navigation_entries).find(item => item.page === 'analysis')
    analysisEntry.view = 'curve'
    const navigateDirectlyToCurve = route => route.fulfill({ json: capabilities })
    const showEmptyRuns = route => route.fulfill({ json: [] })
    await page.route(capabilitiesUrl, navigateDirectlyToCurve)
    await page.route(runsUrl, showEmptyRuns)
    try {
      await page.reload()
      await page.getByTestId('workspace').waitFor()
      await goAnalysis()
      await host.locator('.analysis-inline-review .analysis-create').getByLabel('批次名称').waitFor()
      assert.equal(requests, 7, 'the expanded form in an empty review asks for its candidates')
      checks.push('批次为空并直接进入复核时，默认展开的创建表单正常加载候选')
    } finally {
      await page.unroute(capabilitiesUrl, navigateDirectlyToCurve)
      await page.unroute(runsUrl, showEmptyRuns)
    }
  } finally {
    releaseHeld?.()
    await page.unroute(optionsUrl, routeOptions)
  }
}
