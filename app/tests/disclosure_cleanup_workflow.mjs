import assert from 'node:assert/strict'
import { copyFile } from 'node:fs/promises'
import path from 'node:path'
import { call, navigate, setWorkspaceTheme } from './contract_browser_support.mjs'

export async function checkDisclosureCleanup(page, data, output, checks, logIn) {
  await navigate(page, 'methods', '方法管理与参数', '[data-testid="methods-page"]')
  const methods = page.getByTestId('methods-page')
  await methods.locator('.method-context-status').waitFor()
  assert.equal(await methods.getByText('版本信息', { exact: true }).count(), 0)
  assert.equal(await methods.getByText('最新内容摘要', { exact: false }).count(), 0)
  await methods.getByRole('button', { name: '保存', exact: true }).waitFor()

  const discovered = page.waitForResponse(response => response.url().endsWith('/legacy-migration/sources'))
  await navigate(page, 'tools', '旧数据迁移', '[data-testid="legacy-migration-page"]')
  const candidateSource = await (await discovered).json()
  assert.ok(candidateSource.roots.length && candidateSource.candidates.length)
  const picker = page.getByRole('region', { name: '自动检测旧版文件' })
  const candidate = picker.locator('.legacy-source-list button:enabled').first()
  await candidate.click()
  assert.match(await page.getByLabel('方法库 · DIRECT.MTD').inputValue(), /\.mtd$/i)
  assert.equal(await picker.getByText(/^已检测目录/).count(), 0)
  await picker.getByRole('button', { name: '选择旧版目录', exact: true }).waitFor()

  const datPath = path.join(data, 'disclosure.dat')
  await copyFile(new URL('../../Spec Source/Bin/DATA/测试15-5_20190421_1842.dat', import.meta.url), datPath)
  const imported = await call(page, '/api/v1/legacy-migration/open-file', { purpose: 'reports', path: datPath })
  const report = await call(page, '/api/v1/reports', { report_number: 'PANEL-TEST', legacy_result_ids: imported.record_ids })
  await navigate(page, 'data', '打印与导出', '[data-testid="reports-page"]')
  const reports = page.getByTestId('reports-page')
  await reports.getByLabel('选择报告版本').selectOption(String(report.id))
  await reports.locator('.report-summary').getByText('PANEL-TEST v1', { exact: true }).waitFor()
  assert.equal(await reports.getByText('版本详情', { exact: true }).count(), 0)
  assert.equal(await reports.getByText(report.model_sha256, { exact: true }).count(), 0)
  await reports.locator('.report-output').getByRole('button', { name: '预览', exact: true }).click()
  await reports.getByRole('dialog').locator('iframe').waitFor()
  await reports.getByRole('dialog').getByRole('button', { name: '关闭', exact: true }).click()
  checks.push('method and report version displays remain usable after removing technical panels; discovered migration paths remain selectable')

  const longDetails = JSON.stringify({ change: '审计原文', content: 'ABC0123456789'.repeat(140), end: '详情结尾' })
  await page.route('**/api/v1/audit', async route => {
    const response = await route.fetch()
    const events = await response.json()
    assert.ok(events.length > 0)
    await route.fulfill({ response, json: [{ ...events[0], details_json: longDetails }, ...events.slice(1)] })
  }, { times: 1 })
  await page.setViewportSize({ width: 1060, height: 680 })
  await setWorkspaceTheme(page, 'dark')
  await navigate(page, 'system', '审计记录', '.audit-table')
  const details = page.locator('.audit-table .audit-details').first()
  await details.waitFor()
  assert.equal(await details.textContent(), longDetails)
  assert.equal(await details.evaluate(node => getComputedStyle(node).userSelect), 'text')
  assert.equal(await page.locator('.audit-table details').count(), 0)
  assert.ok(await details.evaluate(node => {
    const scroller = node.closest('.auth-table-wrap')
    return node.scrollWidth <= node.clientWidth + 1 && node.scrollHeight > node.clientHeight
      && scroller.scrollWidth <= scroller.clientWidth + 1 && node.closest('tr').cells[2].clientWidth >= 150
  }))
  await details.evaluate(node => { node.scrollTop = node.scrollHeight })
  assert.ok(await details.evaluate(node => node.scrollTop > 0))
  await details.evaluate(node => { node.scrollTop = 0 })
  await page.screenshot({ path: path.join(output, 'audit-details-dark-1060.png') })
  checks.push('audit displays complete selectable details and wraps a long unbroken value inside the table at 1060px')

  const task = await call(page, '/api/v1/dispersion/tasks', {
    name: '版本管理验证', ccd_indices: [0], frame_count: 1, dark_frame_count: 0, pre_excitation_seconds: 0,
    lines: [250, 251, 252, 253].map((wavelength_nm, index) => ({
      element: 'Cu', wavelength_nm, ccd_index: 0, actual_position: 100 + 100 * index,
    })),
  })
  const taskUrl = `/api/v1/dispersion/tasks/${task.id}`
  await call(page, `${taskUrl}/start`, {})
  assert.equal((await call(page, `${taskUrl}/step`, {})).status, 'completed')
  const fitted = await call(page, `${taskUrl}/calibrations/fit`, { degree: 2 })

  const openVersions = async current => {
    await navigate(current, 'analysis-tests', '色散曲线', '[data-testid="dispersion-page"][data-view="curve"]')
    const host = current.getByTestId('dispersion-page')
    await host.locator('.dispersion-sidebar > header').click({ button: 'right' })
    await current.getByRole('menuitem', { name: '色散曲线版本管理', exact: true }).click()
    const dialog = current.getByRole('dialog', { name: '色散曲线版本管理', exact: true })
    assert.equal(await dialog.getByRole('heading', { name: '色散曲线版本管理', exact: true }).count(), 1)
    assert.equal(await dialog.locator('details').count(), 0)
    return dialog
  }
  const versions = await openVersions(page)
  const renamed = page.waitForResponse(response => new URL(response.url()).pathname.endsWith(`/dispersion/calibrations/${fitted.id}/manage`))
  page.once('dialog', dialog => dialog.accept('一号色散验证曲线'))
  await versions.getByRole('button', { name: '重命名', exact: true }).click()
  assert.equal((await renamed).status(), 200)
  await versions.getByText(/一号色散验证曲线/).waitFor()
  await page.screenshot({ path: path.join(output, 'dispersion-versions-dark-1060.png') })

  const role = await call(page, '/api/v1/roles', { name: 'dispersion-panel-reader', permission_keys: ['dispersion.read'] })
  await call(page, '/api/v1/users', { username: 'dispersion-reader', password: 'dispersion-test-password', role_ids: [role.id] })
  const readContext = await page.context().browser().newContext()
  try {
    const reader = await readContext.newPage()
    await reader.goto(new URL('/', page.url()).href)
    await logIn(reader, 'dispersion-reader', 'dispersion-test-password')
    const readOnly = await openVersions(reader)
    await readOnly.getByText(/一号色散验证曲线/).waitFor()
    for (const name of ['重命名', '归档', '删除草稿']) {
      assert.equal(await readOnly.getByRole('button', { name, exact: true }).isDisabled(), true)
    }
  } finally {
    await readContext.close()
  }
  await versions.getByRole('button', { name: '关闭色散曲线版本管理' }).click()
  await page.setViewportSize({ width: 1440, height: 900 })
  await setWorkspaceTheme(page, 'light')
  checks.push('dispersion version management opens directly, administrator renames the real version, and read-only buttons remain disabled')
}
