import assert from 'node:assert/strict'
import { copyFile, readFile, readdir, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { call, navigate } from './contract_browser_support.mjs'

export async function checkSpectralWorkFiles(page, checks) {
  const directory = (await call(page, '/api/v1/settings/work-directory')).directory
  const names = await readdir(directory)
  const migrations = []
  const track = r => { if (r.url().endsWith('/legacy-migration/open-file')) migrations.push(r.url()) }
  page.on('request', track)
  const open = async (purpose, extension) => {
    const [file] = names.filter(name => name.endsWith('.' + extension))
    assert.ok(file)
    const control = page.locator(`[data-purpose="${purpose}"]:visible`)
    await control.locator(':scope > button').click()
    const input = control.locator('textarea')
    await input.fill(path.join(directory, file))
    const pending = page.waitForResponse(r => r.url().endsWith('/settings/open-work-file'))
    await control.getByRole('button', { name: '打开并保存' }).click()
    const response = await pending
    assert.equal(response.status(), 200, await response.text())
    const opened = await response.json()
    assert.equal(opened.kind, extension === 'wdt' ? 'dispersion' : 'evaporation')
    assert.equal(opened.task_id, 1)
    await input.waitFor({ state: 'hidden', timeout: 10000 })
    return opened
  }
  const assertGroup = async result => {
    await page.locator(`.spectrum-viewer-page[data-file-group="${result.file_group}"] .spectrum-record-row[aria-current="true"]`)
      .waitFor({ timeout: 10000 })
  }
  await navigate(page, 'analysis-tests', '谱图查看', '[data-testid="spectrum-viewer-page"]')
  for (const ext of ['edt', 'wdt']) await assertGroup(await open('spectra', ext))
  await navigate(page, 'analysis-tests', '蒸发曲线', '[data-testid="evaporation-spectrum-page"]')
  await assertGroup(await open('evaporation', 'edt'))
  await navigate(page, 'analysis-tests', '色散曲线', '[data-testid="dispersion-page"][data-view="curve"]')
  await open('dispersion', 'wdt')
  await page.locator('.dispersion-task-list tr[aria-selected="true"]').waitFor({ timeout: 10000 })
  await navigate(page, 'tools', '导入预备摄谱文件', '.prepared-import-page')
  const result = await open('edt-conversion', 'edt')
  assert.equal(await page.getByLabel('导入蒸发文件', { exact: true }).inputValue(), 'task:' + result.task_id)
  assert.equal(await page.getByLabel('导入区间', { exact: true }).inputValue(), '1-3')
  page.off('request', track)
  assert.deepEqual(migrations, [])
  checks.push('新版 EDT、WDT 在谱图和对应曲线中打开，预备摄谱导入定位到原蒸发任务及全区间')
}

export async function checkWorkFiles(page, checks, data, output) {
  const directory = '/api/v1/settings/work-directory'
  const files = (await call(page, directory)).directory
  const entries = (await readdir(files)).sort().map(name => path.join(files, name))
  const strength = entries.find(file => file.endsWith('.pdt'))
  const result = entries.find(file => file.endsWith('.dat'))
  const samples = entries.filter(file => file.endsWith('.cdt'))
  const intervals = entries.filter(file => file.endsWith('.cmt'))
  assert.ok(strength && result && samples.length === 2 && intervals.length === 1)
  await navigate(page, 'tools', '软件设置', '#device-panel-device')
  const form = page.getByRole('form', { name: '数据保存位置' })
  await form.getByRole('status').waitFor()
  assert.equal(await form.getByLabel('数据文件夹').inputValue(), data)
  assert.equal(files, path.join(data, '样品工作文件'))
  assert.equal(await page.getByRole('textbox', { name: '样品工作目录' }).count(), 0)
  assert.equal(await page.getByRole('button', { name: /保存工作目录|恢复默认目录/ }).count(), 0)
  await form.scrollIntoViewIfNeeded()
  await page.screenshot({ path: path.join(output, 'work-directory.png') })
  const migrations = []
  const track = r => { if (r.url().endsWith('/legacy-migration/open-file')) migrations.push(r.url()) }
  page.on('request', track)
  const open = async (purpose, file, failure) => {
    const control = page.locator('[data-purpose="' + purpose + '"]:visible')
    await control.locator(':scope > button').click()
    const input = control.locator('textarea')
    assert.equal(await input.inputValue(), files + path.sep)
    await input.fill(file)
    const pending = page.waitForResponse(r => r.url().endsWith('/api/v1/settings/open-work-file')
      && r.request().postDataJSON().path === file.split('\n').at(-1))
    await control.getByRole('button', { name: '打开并保存' }).click()
    const response = await pending
    if (failure) {
      assert.equal(response.status(), failure.status, await response.text())
      if (failure.status === 200) assert.deepEqual(await response.json(), { legacy: true })
      await control.getByRole('alert').filter({ hasText: failure.message }).waitFor({ timeout: 10000 })
      await control.getByRole('button', { name: '关闭文件打开面板' }).click()
      return
    }
    assert.equal(response.status(), 200, await response.text())
    const opened = await response.json()
    assert.equal(opened.legacy, undefined)
    await input.waitFor({ state: 'hidden', timeout: 10000 })
    return opened
  }
  await navigate(page, 'analysis-tests', '谱图查看', '[data-testid="spectrum-viewer-page"]')
  const averaged = await open('spectra', samples[0])
  assert.deepEqual(averaged.sample_ids, [1, 2, 3])
  const current = page.locator('.spectrum-record-row[aria-current="true"]')
  await current.filter({ hasText: 'S1' }).waitFor({ timeout: 10000 })
  assert.equal(await page.locator('.spectrum-record-row').count(), 3)
  const interval = await open('spectra', intervals[0])
  assert.equal(interval.sample_ids.length, 2)
  await current.filter({ hasText: 'CMT-TEST' }).waitFor({ timeout: 10000 })
  assert.equal(await page.locator('.spectrum-record-row').count(), 2)
  for (const index of [1, 0]) {
    await page.locator(`.spectrum-record-row[data-index="${index}"] td:nth-child(3) button`).click()
    await page.locator(`.spectrum-record-row[data-index="${index}"][aria-current="true"]`)
      .filter({ hasText: 'CMT-TEST' }).waitFor({ timeout: 10000 })
  }
  await navigate(page, 'data', '重新计算', '[data-testid="postprocessing-page"]')
  await open('recalculate', strength)
  await page.getByText(/使用文件强度.*#1/).waitFor()
  const broken = path.join(data, '损坏的新版.PDT')
  await writeFile(broken, '{"format":"geospectrum-intensity-v1",')
  await open('recalculate', broken, { status: 422, message: /损坏|不完整|无法读取/ })
  await page.getByText(/使用文件强度.*#1/).waitFor()
  const calculated = page.waitForResponse(r => r.url().endsWith('/postprocessing/recalculations') && r.request().method() === 'POST')
  await page.getByRole('button', { name: '执行精确重算' }).click()
  const batch = await calculated
  assert.equal(batch.request().postDataJSON().intensity_run_id, 1)
  assert.equal((await batch.json()).status, 'completed')
  await page.screenshot({ path: path.join(output, 'work-recalculation.png') })
  await navigate(page, 'data', '打印与导出', '[data-testid="data-processing-page"]')
  for (const [tab, purpose, file] of [['强度数据', 'intensity', strength], ['分析报告', 'reports', result]]) {
    await page.getByRole('tab', { name: tab, exact: true }).click()
    await open(purpose, file)
    assert.equal(await page.locator('.output-source-selector select:visible').inputValue(), '1')
    if (purpose === 'intensity') {
      const download = page.waitForEvent('download')
      await page.getByTestId('analysis-intensity-output').getByRole('button', { name: 'Excel', exact: true }).click()
      const table = await readFile(await (await download).path(), 'utf8')
      assert.ok(table.includes('强度编号') && table.includes('峰值') && table.includes('N1'))
    } else {
      await page.getByRole('button', { name: '预览报告', exact: true }).click()
      const dialog = page.locator('.report-preview-modal')
      await dialog.getByRole('combobox', { name: '导出格式', exact: true }).selectOption('pdf')
      const download = page.waitForEvent('download')
      await dialog.getByRole('button', { name: /^(确认并)?导出$/ }).click()
      const pdf = await readFile(await (await download).path())
      assert.equal(pdf.subarray(0, 5).toString(), '%PDF-')
      await dialog.getByRole('button', { name: '关闭', exact: true }).click()
    }
  }
  await page.getByRole('tab', { name: '全时数据', exact: true }).click()
  const full = await open('full-time', intervals[0])
  assert.deepEqual(full.sample_ids, interval.sample_ids)
  assert.equal(await page.locator('.output-source-selector select:visible').inputValue(), 'task:' + full.task_id)
  checks.push('单个 CDT 打开三次重复，单个 CMT 浏览两次重复，全时数据选中同一批次')
  await navigate(page, 'analysis-tests', '样品分析', '.analysis-workbench')
  const original = new URL('../../Spec Source/Bin/DATA/AgBSn最大值-20S_20261203_0041.cdt', import.meta.url)
  const old = path.join(data, '旧版样品.CDT')
  await copyFile(original, old)
  await open('analysis', [samples[0], old].join('\n'), { status: 200, message: '旧版文件请逐个打开' })
  const created = page.waitForResponse(r => r.url().endsWith('/api/v1/analyses/runs') && r.request().method() === 'POST')
  await open('analysis', samples.join('\n'))
  const response = await created
  assert.equal(response.status(), 201, await response.text())
  assert.deepEqual(response.request().postDataJSON().acquisition_sample_ids, [1, 2, 3, 4, 5, 6])
  page.off('request', track)
  assert.deepEqual(migrations, [])
  checks.push('单一数据保存位置、新版 CDT 多选、PDT 强度重算及 Excel、DAT 报告 PDF，损坏 PDT 和新旧混选均未发起旧版迁移')
}
