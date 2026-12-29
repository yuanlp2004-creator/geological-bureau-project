import assert from 'node:assert/strict'
import { copyFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { call, navigate, setWorkspaceTheme } from './contract_browser_support.mjs'

const originals = fileURLToPath(new URL('../../Spec Source/Bin/DATA/', import.meta.url))
const tabs = [
  ['分析报告', '报告数据', 'reports', '测试15-5_20190421_1842.dat', '测试15-5_20260529_0805.dat'],
  ['强度数据', '分析批次', 'intensity', '测试15-5_20190421_1842.pdt', '测试15-5_20260531_1755.pdt'],
  ['全时数据', '全时批次', 'full-time', '生产用方法_20170526_1135.cmt', '测试15-5_20170509_[2-16].cmt'],
]

export async function checkOutputHistory(page, checks, data, output) {
  const heading = page.getByTestId('page-heading')
  const visit = () => navigate(page, 'data', '打印与导出', '[data-testid="data-processing-page"]')
  const button = (name) => heading.getByRole('button', { name, exact: true })
  const select = label => page.getByLabel(label, { exact: true })
  const ready = async () => page.waitForFunction(() => {
    const open = document.querySelector('.app-page-heading-actions .open-legacy-file > button')
    return open && !open.disabled && open.textContent === '打开文件'
  })
  const order = async (label, names) => {
    await ready()
    const state = await select(label).evaluate(el => ({
      selected: el.selectedIndex, names: [...el.options].map(o => o.text.split('（')[0])
    }))
    assert.deepEqual(state, { selected: 0, names })
  }
  const open = async (name, rejectWrongType = false) => {
    const copy = path.join(data, name)
    await copyFile(path.join(originals, name), copy)
    await button('打开文件').click()
    await heading.getByRole('textbox').fill(copy)
    if (rejectWrongType) {
      const calls = []
      const track = r => { if (/\/(open-file|open-work-file)$/.test(r.url())) calls.push(r.url()) }
      page.on('request', track)
      await button('打开并保存').click()
      await heading.getByRole('alert').filter({ hasText: '请选择支持的文件类型' }).waitFor()
      page.off('request', track)
      assert.deepEqual(calls, [])
      await button('关闭文件打开面板').click()
      return
    }
    const classified = page.waitForResponse(r => r.url().endsWith('/settings/open-work-file'))
    const saved = page.waitForResponse(r => r.url().endsWith('/legacy-migration/open-file'), {timeout: 120000})
    await button('打开并保存').click()
    assert.deepEqual(await (await classified).json(), { legacy: true })
    const response = await saved
    assert.equal(response.status(), 200, response.ok() ? '' : await response.text())
    await heading.getByRole('textbox').waitFor({state:'hidden'})
    if (name.endsWith('.cmt')) {
      assert.match(response.headers()['content-type'], /^application\/x-ndjson/)
      const events = (await response.text()).trim().split('\n').map(line => JSON.parse(line))
      assert.equal(events.at(-1).type, 'opened')
      assert.ok(events.slice(0, -1).every(event => event.type === 'header'))
      return events.at(-1).data
    }
    return response.json()
  }
  await visit()
  for (const [tab, label, purpose, first, second] of tabs) {
    await heading.getByRole('tab', { name: tab, exact: true }).click()
    await ready()
    assert.equal(await button('打开文件').count(), 1)
    assert.equal(await button('刷新').count(), 1)
    assert.equal(await heading.locator('.open-legacy-file').getAttribute('data-purpose'), purpose)
    assert.ok(await select(label).isDisabled())
    const initial = await open(first)
    await order(label, [first])
    const originalId = await select(label).inputValue()
    const other = await open(second)
    await order(label, [second, first])
    const otherId = await select(label).inputValue()
    const again = await open(first)
    assert.ok(again.reused)
    assert.deepEqual(again.record_ids, initial.record_ids)
    await order(label, [first, second])
    assert.equal(await select(label).inputValue(), originalId)
    await select(label).selectOption(otherId)
    await order(label, [second, first])
    if (purpose === 'reports') {
      const pending = page.waitForResponse(r => r.url().endsWith('/api/v1/reports') && r.request().method() === 'POST')
      await page.getByRole('button', { name: '预览报告', exact: true }).click()
      const report = await pending
      assert.equal(report.status(), 201)
      assert.deepEqual(report.request().postDataJSON().legacy_result_ids, other.record_ids)
      await page.getByRole('dialog').locator('iframe').waitFor()
      await page.getByRole('dialog').getByRole('button', {name:'关闭', exact:true}).click()
    } else if (purpose === 'intensity') {
      const table = page.locator('.intensity-table-scroll')
      await table.waitFor()
      const shown = await table.innerText()
      await open(tabs[0][3], true)
      assert.equal(await table.innerText(), shown)
      await order(label, [second, first])
    } else {
      const { sources } = await call(page, '/api/v1/postprocessing/full-time')
      const batch = sources.find(source => source.source_sha256 === other.source_sha256)
      assert.equal(batch.record_count, other.record_ids.length)
      assert.ok(batch.burn_count > 0)
      assert.equal(await select('全时结束帧').inputValue(), String(batch.burn_count))
      assert.equal(await select('全时起始帧').inputValue(), '1')
    }
    await button('刷新').click()
    await order(label, [second, first])
    checks.push(tab + ' 真实文件、重复打开置顶、下拉切换与刷新')
  }
  await page.reload()
  await page.getByTestId('workspace').waitFor()
  await visit()
  for (const [width, height, theme] of [[1440, 900, 'light'], [1060, 680, 'dark']]) {
    await page.setViewportSize({ width, height })
    await setWorkspaceTheme(page, theme)
    for (const [tab, label, purpose, first, second] of tabs) {
      await heading.getByRole('tab', { name: tab, exact: true }).click()
      await order(label, [second, first])
      if (purpose === 'intensity') await page.locator('.intensity-table-scroll').waitFor()
      const bounds = await heading.evaluate(el => {
        const head = el.querySelector('.app-page-heading-inner').getBoundingClientRect()
        const actions = el.querySelector('.file-actions').getBoundingClientRect()
        return [Math.abs(head.right - actions.right), document.documentElement.scrollWidth - innerWidth]
      })
      assert.ok(bounds.every(n => n <= 1), JSON.stringify(bounds))
      await page.screenshot({ path: path.join(output, purpose + '-' + width + '.png') })
    }
  }
  await setWorkspaceTheme(page, 'light')
  await page.setViewportSize({width: 1280, height: 720})
  checks.push('重载后独立恢复三种来源，宽窄两种布局操作区均贴齐标题右侧')
  await heading.getByRole('tab', { name: '分析报告', exact: true }).click()
  await ready()
  await checkHistoricalReport(page, checks, button('刷新'))
}

async function checkHistoricalReport(page, checks, refresh) {
  const root = '/api/v1/reports'
  const [first] = await call(page, root)
  const frozen = await call(page, root + '/' + first.id + '/confirm', {})
  const source = frozen.model.legacy_sources[0].id
  const payload = { legacy_result_ids: [source], report_number: '历史报告',
    filters: { sample_name: frozen.model.rows[0].sample_name, element: frozen.model.rows[0].element } }
  for (let i = 0; i < 200; i++) await call(page, root, payload)
  const host = page.getByTestId('reports-page')
  const picker = host.getByRole('combobox', { name: '选择报告版本', exact: true })
  const older = host.getByRole('button', { name: '加载更早报告', exact: true })
  await page.setViewportSize({ width: 1060, height: 680 })
  await refresh.click()
  await older.waitFor()
  const ids = () => picker.evaluate(el => [...el.options].slice(1).map(o => Number(o.value)))
  assert.equal((await ids()).length, 50)
  // An intervening insert must not shift the cursor and duplicate a row.
  await call(page, root, payload)
  for (const count of [100, 150, 200, 201]) {
    await older.click()
    await picker.locator('option').nth(count).waitFor({ state: 'attached' })
    assert.equal(new Set(await ids()).size, count)
  }
  assert.equal(await older.count(), 0)
  await picker.selectOption(String(first.id))
  await host.locator('.report-summary').getByText(first.report_number + ' v' + first.version, { exact: true }).waitFor()
  assert.match(await picker.locator('option:checked').innerText(), new RegExp('旧 DAT #' + source))
  await refresh.click()
  await older.waitFor()
  assert.equal(await picker.inputValue(), String(first.id))
  assert.ok(await host.locator('.report-output').evaluate(el => el.scrollWidth <= el.clientWidth + 1))
  await host.getByRole('button', { name: '预览', exact: true }).click()
  const preview = host.getByRole('dialog')
  await preview.frameLocator('iframe').getByText(first.report_number, { exact: false }).first().waitFor()
  const download = page.waitForEvent('download')
  const exporting = page.waitForResponse(r => r.url().endsWith(root + '/' + first.id + '/exports'))
  await preview.getByRole('button', { name: '导出', exact: true }).click()
  assert.equal((await exporting).status(), 200)
  assert.equal(await (await download).failure(), null)
  assert.equal((await call(page, root + '/' + first.id)).model_sha256, frozen.model_sha256)
  await preview.getByRole('button', { name: '关闭', exact: true }).click()
  checks.push('201 份报告跨页无重复，并发新增不打乱顺序，刷新保留旧确认件且可按原快照导出')

  // Another report entry point can confirm the draft that is open here.
  const newest = (await ids())[0]
  await picker.selectOption(String(newest))
  const chip = host.locator('.report-output .state-chip')
  await chip.filter({ hasText: '草稿' }).waitFor()
  const confirmed = await call(page, root + '/' + newest + '/confirm', {})
  assert.equal(confirmed.status, 'confirmed')
  await refresh.click()
  await picker.locator('option:checked').filter({ hasText: '已确认' }).waitFor({ state: 'attached' })
  await chip.filter({ hasText: '已确认' }).waitFor({ timeout: 5000 })
  assert.equal(await picker.inputValue(), String(newest))
  await host.getByRole('button', { name: '预览', exact: true }).click()
  await preview.getByRole('button', { name: '导出', exact: true }).waitFor()
  assert.equal(await preview.getByRole('button', { name: '确认并导出', exact: true }).count(), 0)
  await preview.getByRole('button', { name: '关闭', exact: true }).click()
  checks.push('在其他入口确认后刷新，已选版本、状态和预览操作保持一致')
}
