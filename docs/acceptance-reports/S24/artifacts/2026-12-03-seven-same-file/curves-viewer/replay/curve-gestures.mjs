import { copyFile, readFile } from 'node:fs/promises'
import path from 'node:path'
import { runReplay } from './browser-support.mjs'

await runReplay('new-curve-gestures.json', async ({
  page, data, sourceDir, evidence, summary, step, assert, button, label,
  openFile, call, canvas, exposure, placePointer, samplePoint, sha,
  waitForSpectrumInk, openViewerPlotMenu,
}) => {
  const selected = process.argv.find(value => value.startsWith('--only='))?.split('=')[1]
  async function open(kind, pageName, testId, opener) {
    const filename = `20141029_测试.${kind.toLowerCase()}`
    const original = path.join(sourceDir, filename)
    const copy = path.join(data, filename)
    await copyFile(original, copy)
    const digest = sha(await readFile(original))
    assert.equal(sha(await readFile(copy)), digest)
    await page.reload()
    await page.getByTestId('workspace').waitFor()
    const navigation = page.locator('[data-navigation-group=analysis-tests]')
    await navigation.focus()
    await navigation.press('ArrowRight')
    await page.getByRole('menuitem', { name: new RegExp(`^${pageName}`) }).click()
    const scope = page.getByTestId(testId)
    await scope.waitFor()
    const result = await openFile(page, page, opener, copy)
    assert.equal(result.source_sha256.toUpperCase(), digest)
    summary.files[kind] = { filename, sha256: digest, recordCount: result.record_ids.length }
    return { scope, result }
  }
  function response(suffix, method) {
    return page.waitForResponse(result => new URL(result.url()).pathname.endsWith(suffix) && result.request().method() === method)
  }
  async function waitRead(readout, pattern) {
    await readout.filter({ hasText: pattern }).waitFor()
    return readout.innerText()
  }

  if (!selected || selected === 'WDT') await step('WDT cross-CCD fit, interval, line edit, saved positions, delete', async () => {
    const { scope, result } = await open('WDT', '色散曲线', 'dispersion-page', '打开色散文件')
    await scope.locator('.dispersion-task-list').getByRole('button', { name: 'D13-1', exact: true }).first().click()
    await waitForSpectrumInk(scope)
    const endpoint = `/api/v1/dispersion/tasks/${result.task_ids[0]}`
    for (const point of ['1,101', '1,601', '2,153', '2,353']) {
      await samplePoint(page, scope, point)
      const request = response('/line-points', 'POST')
      await button(scope, '增加谱线').click()
      assert.equal((await request).status(), 201)
    }
    await button(scope, '拟合曲线').click()
    const dialog = page.getByRole('dialog', { name: '色散曲线', exact: true })
    const wave = index => label(dialog, `谱线${index}波长（nm）`)
    const fitter = button(dialog, '拟合曲线')
    const save = button(dialog, '保存曲线')
    const rows = () => dialog.locator('tbody tr').evaluateAll(lines => lines.map(row =>
      [...row.cells].map(cell => cell.querySelector('input')?.value ?? cell.innerText)))
    const coefficients = () => dialog.locator('.dispersion-legacy-results dd').allTextContents()
    const reFit = async () => {
      const request = response('/calibrations/fit', 'POST')
      await fitter.click()
      const result = await request
      assert.equal(result.status(), 201, await result.text())
      await dialog.locator('.dispersion-save-button:enabled').waitFor()
      return { result: await result.json(), rows: await rows(), coefficients: await coefficients() }
    }
    for (const [index, wavelength] of [250, 255, 278, 280].entries()) {
      await wave(index + 1).fill(String(wavelength))
      await wave(index + 1).press('Enter')
      if (index < 3) await dialog.locator(`input[aria-label="谱线${index + 2}波长（nm）"]:focus`).waitFor()
    }
    const fitted = await reFit()
    assert.deepEqual(fitted.rows.map(row => row[2]), ['(1,101)', '(1,601)', '(2,153)', '(2,353)'])
    assert.equal(fitted.rows[2][3], '2900.6')

    await wave(1).fill('159')
    await wave(1).press('Tab')
    assert.equal(await wave(1).inputValue(), '250.0000')
    assert.ok(await save.isEnabled())
    const interval = label(dialog, 'CCD间隔（μm）')
    assert.equal(await label(dialog, 'CCD区间').inputValue(), '-1')
    assert.ok(await interval.isDisabled())
    await label(dialog, 'CCD区间').selectOption('0')
    const initialGap = await interval.inputValue()
    assert.equal(initialGap, '9809')
    await label(dialog, '标尺（μm）').selectOption('5')
    const gapRequest = response('/gaps/0', 'PATCH')
    await button(dialog, '增大CCD间隔').click()
    assert.equal((await gapRequest).status(), 200)
    await dialog.getByText('谱线或CCD间隔已改变，请重新拟合。', { exact: true }).waitFor()
    const adjusted = { interval: await interval.inputValue(), rows: await rows(), coefficients: await coefficients(), saveDisabled: await save.isDisabled() }
    assert.equal(adjusted.interval, '9814')
    assert.equal(adjusted.rows[2][3], '2901.0')
    assert.equal(adjusted.rows[2][4], '')
    assert.ok(adjusted.saveDisabled)
    assert.equal((await call(page, endpoint)).calibrations.length, 1)
    await page.screenshot({ path: path.join(evidence, 'new-wdt-gap-adjusted.png') })
    const refitted = await reFit()

    await wave(1).fill('250.01')
    await wave(1).press('Enter')
    await dialog.getByText('谱线或CCD间隔已改变，请重新拟合。', { exact: true }).waitFor()
    assert.ok(await save.isDisabled())
    assert.equal((await call(page, endpoint)).lines[0].wavelength_nm, 250.01)
    const edited = { wavelength: await wave(1).inputValue(), rows: await rows(), coefficients: await coefficients(), saveDisabled: await save.isDisabled() }
    const finalFit = await reFit()
    await save.click()
    const saveDialog = page.getByRole('dialog', { name: '保存色散曲线', exact: true })
    const name = '同 WDT 1-2 CCD 间隔复核'
    await label(saveDialog, '色散曲线名称').fill(name)
    const saved = page.waitForResponse(result => result.url().includes('/save?name=') && result.request().method() === 'POST')
    await button(saveDialog, '保存').click()
    const saveResponse = await saved
    assert.equal(saveResponse.status(), 200, await saveResponse.text())
    await dialog.waitFor({ state: 'hidden' })
    const beforePositions = await call(page, endpoint)
    const version = beforePositions.calibrations.find(item => item.state === 'published' && item.name === name)
    assert.ok(version)

    const firstLine = beforePositions.lines[0]
    const lineMenu = page.getByRole('menu', { name: '谱线位置菜单' })
    const lineControl = id => scope.locator(`[data-line-id="${id}"] button`)
    async function lineAction(id, action) {
      await lineControl(id).click({ button: 'right' })
      await lineMenu.getByRole('menuitem', { name: action, exact: true }).click()
    }
    const waitReady = () => scope.locator('button[aria-label="拟合曲线"]:enabled').waitFor()
    await lineAction(firstLine.id, '保存全部位置')
    await waitReady()
    await button(scope, '拟合曲线').focus()
    const move = response(`/lines/${firstLine.id}/move`, 'POST')
    await page.keyboard.press('Control+ArrowRight')
    assert.equal((await move).status(), 200)
    await waitReady()
    const moved = (await call(page, endpoint)).lines.find(line => line.id === firstLine.id).located_position
    assert.equal(moved, firstLine.located_position + 1)
    await lineAction(firstLine.id, '还原全部位置')
    await waitReady()
    const restored = (await call(page, endpoint)).lines.find(line => line.id === firstLine.id).located_position
    assert.equal(restored, firstLine.located_position)

    const lastLine = beforePositions.lines.at(-1)
    const deletion = response(`/lines/${lastLine.id}`, 'DELETE')
    await lineAction(lastLine.id, '删除谱线')
    const deleteResponse = await deletion
    assert.ok(deleteResponse.ok())
    await lineControl(lastLine.id).waitFor({ state: 'detached' })
    assert.ok(await button(scope, '拟合曲线').isDisabled())
    const after = await call(page, endpoint)
    assert.equal(after.lines.length, 3)
    assert.ok(after.calibrations.some(item => item.id === version.id && item.state === 'published'))
    assert.ok((await call(page, '/api/v1/dispersion/options')).calibration_versions.some(item => item.id === version.id))
    return { initialGap, fitted, adjusted, refitted, edited, finalFit, published: version, saveStatus: saveResponse.status(),
      positionsOneBased: [firstLine.located_position, moved, restored].map(index => index + 1),
      deletedLine: { id: lastLine.id, status: deleteResponse.status() }, rowsAfterDelete: after.lines.length,
      fitAfterDeleteDisabled: await button(scope, '拟合曲线').isDisabled() }
  })

  if (!selected || selected === 'EDT') await step('EDT exposure limits and mouse detail freezes', async () => {
    const { scope, result } = await open('EDT', '蒸发曲线', 'evaporation-spectrum-page', '打开蒸发文件')
    await waitForSpectrumInk(scope, { id: `raw:${result.record_ids[0]}` })
    const readout = label(scope, '谱图同步读数')
    const side = scope.getByRole('complementary', { name: '分时数据' })
    const dt = text => side.getByText(text, { exact: true }).locator('..').locator('dd')
    const sideValues = () => side.locator('dt').evaluateAll(labels => Object.fromEntries(labels.map(dt => [dt.textContent, dt.nextElementSibling.textContent])))
    const input = label(scope, '曝光区间')
    const raw = `raw:${result.record_ids[0]}`
    const mode = '/api/v1/spectra/' + encodeURIComponent(raw) + '?ccd=0&intensity_mode=legacy_2_0_2'
    const full = (await call(page, mode)).ccd.points[100]
    const subset = (await call(page, mode + '&exposure_start=3&exposure_end=5')).ccd.points[100]
    const details = await call(page, `/api/v1/spectra/${encodeURIComponent(raw)}/point-details?ccd=0&point=100`)

    const timeMenu = async () => (await openViewerPlotMenu(scope)).getByRole('menuitemcheckbox', { name: '显示分时', exact: true })
    const initialToggle = await timeMenu()
    if (await initialToggle.getAttribute('aria-checked') === 'false') await initialToggle.click()
    else await page.keyboard.press('Escape')
    const fullCanvas = await canvas(scope)
    await samplePoint(page, scope, '1,101')
    const fullReadout = await waitRead(readout, /坐标：101 ·.*259\.761108/)

    const invalids = []
    for (const value of ['0-5', '3-19', '5-3']) {
      await input.fill(value)
      await input.press('Enter')
      await scope.locator('input[aria-label="曝光区间"][aria-invalid="true"]').waitFor()
      const issue = { attempted: value, shownValue: await input.inputValue(), readout: await readout.innerText() }
      assert.equal(issue.readout, fullReadout)
      invalids.push(issue)
      await input.press('Escape')
      assert.equal(await input.inputValue(), '1-18')
    }
    const subsetCanvas = await exposure(page, scope, 3, 5)
    await samplePoint(page, scope, '1,101')
    const subsetReadout = await waitRead(readout, /坐标：101 ·.*231\.399994/)
    const coords = await placePointer(page, scope, .22)
    await dt('当前坐标').filter({ hasText: '(1, 101)' }).waitFor()
    const subsetTimeDetail = await sideValues()
    assert.equal(subsetTimeDetail['预激时间'], '3 秒')
    assert.deepEqual(await side.getByRole('region', { name: '积分明细', exact: true }).locator('p span').allTextContents(), ['积分周期 2 秒', '积分次数 18'])
    assert.deepEqual(await side.getByRole('region', { name: '空白明细', exact: true }).locator('p span').allTextContents(), ['空白周期 2 秒', '积分次数 5'])
    assert.equal(Object.keys(subsetTimeDetail).filter(key => /^第\d+次/.test(key)).length, 23)
    for (const row of details.rows) {
      const phase = row.phase === 'burn' ? '积分' : '空白'
      assert.equal(Number(subsetTimeDetail[`第${row.integration}次${phase}强度`]), row.value)
    }
    assert.equal(await input.inputValue(), '3-5')
    assert.equal(await readout.innerText(), subsetReadout)
    assert.ok(await side.locator('.spectrum-point-compact').evaluate(panel => {
      const bounds = panel.getBoundingClientRect()
      const first = panel.querySelector('.point-phase dt').getBoundingClientRect()
      const last = [...panel.querySelectorAll('.point-phase dd')].at(-1).getBoundingClientRect()
      return first.top >= bounds.top && last.bottom <= Math.min(bounds.bottom, innerHeight)
    }), 'The screenshot must show all 23 frames without scrolling')
    await page.screenshot({ path: path.join(evidence, 'new-edt-3-5-point101.png') })
    await page.mouse.click(coords.x, coords.y)
    await placePointer(page, scope, .31)
    await side.getByText('第1次积分强度', { exact: true }).waitFor()
    const mouseFirst = { readout: await readout.innerText(), detail: await sideValues() }
    await page.keyboard.down('Control')
    try {
      await placePointer(page, scope, .63)
      assert.equal(await readout.innerText(), mouseFirst.readout)
      assert.equal(await dt('当前坐标').innerText(), mouseFirst.detail['当前坐标'])
      assert.deepEqual(await sideValues(), mouseFirst.detail)
    } finally {
      await page.keyboard.up('Control')
    }
    const lock = await placePointer(page, scope, .32)
    await page.mouse.click(lock.x, lock.y)
    const lockedRead = await waitRead(readout, /已锁定/)
    const lockedDetail = await sideValues()
    await placePointer(page, scope, .62)
    assert.equal(await readout.innerText(), lockedRead)
    assert.deepEqual(await sideValues(), lockedDetail)
    await page.screenshot({ path: path.join(evidence, 'new-edt-3-5-frozen.png') })
    const unlock = await placePointer(page, scope, .62)
    await page.mouse.click(unlock.x, unlock.y)
    await placePointer(page, scope, .59)
    await side.locator('dd').filter({ hasText: lockedDetail['当前坐标'] }).waitFor({ state: 'detached' })
    const resumed = { readout: await readout.innerText(), detail: await sideValues() }
    assert.notEqual(resumed.detail['当前坐标'], lockedDetail['当前坐标'])
    await (await timeMenu()).click()
    await side.waitFor({ state: 'hidden' })
    await (await timeMenu()).click()
    await placePointer(page, scope, .27)
    await side.waitFor()

    await exposure(page, scope, 1, 18)
    await samplePoint(page, scope, '1,101')
    const restored = await waitRead(readout, /坐标：101 ·.*259\.761108/)
    assert.equal(fullReadout, restored)
    return { full, subset, fullReadout, subsetReadout, restored, invalids, rawAt101: details, subsetTimeDetail,
      chart: { full: fullCanvas, subset: subsetCanvas }, mouseFirst, ctrlFrozen: true,
      clickFrozen: { readout: lockedRead, detail: lockedDetail }, resumed, timeDisplayToggles: true }
  })
})
