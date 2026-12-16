import assert from 'node:assert/strict'
import { copyFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { navigate, setWorkspaceTheme } from './contract_browser_support.mjs'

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
  const open = async (name, status = 200) => {
    const copy = path.join(data, name)
    await copyFile(path.join(originals, name), copy)
    await button('打开文件').click()
    await heading.getByRole('textbox').fill(copy)
    const saved = page.waitForResponse(r => r.url().endsWith('/legacy-migration/open-file'), {timeout: 120000})
    await button('打开并保存').click()
    const response = await saved
    assert.equal(response.status(), status, status === response.status() ? '' : await response.text())
    if (status !== 200) {
      await heading.getByRole('alert').waitFor()
      await button('关闭文件打开面板').click()
      return
    }
    await heading.getByRole('textbox').waitFor({state:'hidden'})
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
      await open(tabs[0][3], 422)
      assert.equal(await table.innerText(), shown)
      await order(label, [second, first])
    } else {
      const frames = JSON.parse(other.records[0].ignition_json).burn_count
      assert.equal(await select('全时结束帧').inputValue(), String(frames))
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
}
