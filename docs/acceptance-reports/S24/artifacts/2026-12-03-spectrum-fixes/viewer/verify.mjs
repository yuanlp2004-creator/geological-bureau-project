import path from 'node:path'
import { copyFile, readFile } from 'node:fs/promises'
import { runReplay } from '../../2026-12-03-seven-same-file/curves-viewer/replay/browser-support.mjs'

await runReplay('viewer.json', async ({
  page, data, sourceDir, step, assert, button, label, openFile, call, samplePoint, exposure, placePointer,
  waitForSpectrumInk, setViewerDisplayMode, sha, evidence,
}) => {
  const methods = await call(page, '/api/v1/methods')
  async function open(methodName, filename, evaporation = false) {
    const method = methods.find(item => item.name === methodName)
    assert.ok(method)
    await call(page, '/api/v1/methods/' + method.id + '/open', {})
    await page.reload()
    const menu = page.locator('[data-navigation-group=analysis-tests]')
    await menu.focus()
    await menu.press('ArrowRight')
    await page.getByRole('menuitem', {name: evaporation ? /^蒸发曲线/ : /^谱图查看/}).click()
    const host = page.getByTestId(evaporation ? 'evaporation-spectrum-page' : 'spectrum-viewer-page')
    await host.waitFor()
    const priorNotice = page.getByRole('button', {name: '继续查看'})
    if (await priorNotice.isVisible()) await priorNotice.click()
    const original = path.join(sourceDir, filename)
    const copy = path.join(data, filename)
    await copyFile(original, copy)
    const result = await openFile(page, page, evaporation ? '打开蒸发文件' : '打开谱文件', copy)
    assert.equal(sha(await readFile(original)), result.source_sha256.toUpperCase())
    await waitForSpectrumInk(host, {id: 'raw:' + result.record_ids[0]})
    return {host, result}
  }
  await step('CDT method notice, sparse CCDs and relative wavelength', async () => {
    const {host,result} = await open('AgBSn最大值-20S', '测试15-5_20170509_[2-16].cdt')
    const notice = page.getByRole('dialog', {name: '谱文件与当前方法不符'})
    await notice.waitFor()
    const text = await notice.locator('p').innerText()
    await button(notice, '继续查看').click()
    await host.locator('.spectrum-record-row').nth(1).click()
    await waitForSpectrumInk(host, {id:'raw:'+result.record_ids[1]})
    const ccd = label(host, '选择CCD')
    assert.deepEqual(await ccd.locator('option').allTextContents(), [1,2,3,5,6].map(i => 'CCD '+i))
    await ccd.selectOption({label:'CCD 5'})
    await host.locator('.legacy-spectrum-banner').filter({hasText:'CCD序号：[5]'}).waitFor()
    await samplePoint(page, host, '2,1065')
    const readout = label(host, '谱图同步读数')
    await readout.filter({hasText:'269.9705 nm'}).waitFor()
    assert.match(await readout.innerText(), /140\.366669/)
    const initial = await readout.innerText()
    const corrections = []
    for (const [action,key] of [['校参考线','F5'], ['校正谱线','F6']]) {
      await button(host,action).focus()
      const pending=page.waitForResponse(r=>r.url().endsWith('/calibration') && r.request().method()==='POST')
      await page.keyboard.press(key)
      const response=await pending
      assert.equal(response.status(),200)
      const {positions}=await response.json()
      assert.ok(positions.some(item=>item.found))
      if (key==='F6') assert.ok(Object.keys(response.request().postDataJSON().prior_positions).length>1)
      corrections.push({key,found:positions.filter(item=>item.found).length})
      await waitForSpectrumInk(host,{id:'raw:'+result.record_ids[1]})
    }
    return {notice:text, ccd: await ccd.locator('option').allTextContents(), readout:initial, corrections}
  })
  await step('EDT saved reference, invalid interval, click and Ctrl', async () => {
    const {host} = await open('测试15-5', '20141029_测试.edt', true)
    const readout = label(host, '谱图同步读数')
    await samplePoint(page, host, '1,101')
    await readout.filter({hasText:'250.0734 nm'}).waitFor()
    const full = await readout.innerText()
    assert.match(full, /259\.761108/)
    const input = label(host, '曝光区间')
    for (const invalid of ['0-5', '3-19', '5-3']) {
      await input.fill(invalid)
      await input.press('Enter')
      assert.equal(await input.inputValue(), '1-18')
    }
    await exposure(page,host,3,5)
    await samplePoint(page,host,'1,101')
    await readout.filter({hasText:'231.399994'}).waitFor()
    const subset = await readout.innerText()
    await placePointer(page,host,.25)
    const panel=host.getByRole('complementary',{name:'分时数据'})
    await panel.getByText('250.0734 nm').waitFor()
    const frames = panel.locator('.point-phase dd')
    assert.equal(await frames.count(),23)
    const verified = await frames.allTextContents()
    const click = await placePointer(page,host,.27)
    await page.mouse.click(click.x,click.y)
    const anchor = await label(host,'定位谱线').inputValue()
    await placePointer(page,host,.65)
    await page.waitForFunction(() => {
      const position=document.querySelector('[aria-label="定位谱线"]').value.split(',')[1]
      const read=document.querySelector('[aria-label="谱图同步读数"]').textContent.match(/坐标：(\d+)/)
      return read && read[1] !== position
    })
    const moved = await readout.innerText()
    assert.equal(await label(host,'定位谱线').inputValue(), anchor)
    await page.keyboard.down('Control')
    await placePointer(page,host,.45)
    assert.equal(await readout.innerText(), moved)
    await page.keyboard.up('Control')
    await page.screenshot({path:path.join(evidence,'edt.png')})
    return {full,subset,frames:verified,clickAnchor:anchor,afterPointerMove:moved}
  })
  await step('CMT contiguous overlay, same-point readings, visible PDF range', async () => {
    const {host,result} = await open('测试15-5','测试15-5_20170509_[2-16].cmt')
    const rows = host.locator('.spectrum-record-row')
    await rows.nth(92).click()
    await waitForSpectrumInk(host,{id:'raw:'+result.record_ids[92],lines:1})
    await rows.nth(93).click({modifiers:['Shift']})
    await button(host,'多样查看').click()
    await waitForSpectrumInk(host,{id:'raw:'+result.record_ids[92],lines:2})
    const table=host.getByRole('region',{name:'多样品同点强度'})
    await samplePoint(page,host,'1,101')
    await table.getByText('627.766663',{exact:true}).waitFor()
    assert.equal(await table.locator('tbody tr').count(),2)
    await table.getByText('463.299988',{exact:true}).waitFor()
    const selected=await table.locator('tbody tr').allTextContents()
    await setViewerDisplayMode(host,'single')
    await button(host,'适合图像').click()
    await button(host,'横向放大').click()
    await button(host,'打印谱图').click()
    const dialog=page.getByRole('dialog',{name:'显示与打印'})
    const pending=page.waitForResponse(r=>r.url().endsWith('/print-pdf'))
    const download=page.waitForEvent('download')
    await button(dialog,'保存谱图 PDF').click()
    const response=await pending
    const file=await download
    assert.equal((await readFile(await file.path())).subarray(0,5).toString(),'%PDF-')
    const points=Number(await response.headerValue('x-visible-point-count'))
    assert.equal(points,1024)
    await button(dialog,'关闭显示与打印').click()
    const group='/api/v1/spectra/sample-numbers?group='+encodeURIComponent('raw:'+result.source_sha256)
    const before=await call(page,group)
    await button(host,'录入样品编号').click()
    const editor=page.getByRole('dialog',{name:'输入样号'})
    const listAccepted=page.waitForResponse(r=>r.url().endsWith('/analyses/sample-numbers/read'))
    await editor.locator('input[type=file]').setInputFiles(path.resolve(sourceDir,
      '../../../docs/acceptance-reports/S24/artifacts/2026-12-03-seven-same-file/legacy/PAIR-3.sam'))
    assert.equal((await listAccepted).status(),200)
    await editor.getByText('样数 3',{exact:false}).last().waitFor()
    const saved=page.waitForResponse(r=>r.url().includes('/spectra/sample-numbers?') && r.request().method()==='PUT')
    await button(editor,'确定').click()
    assert.equal((await saved).status(),200)
    const after=await call(page,group)
    assert.deepEqual(after.records.slice(3),before.records.slice(3))
    assert.deepEqual(after.records.slice(0,3).map(row=>row.sample_name),['1','2','3'])
    assert.equal(result.source_sha256.toUpperCase(),sha(await readFile(path.join(data,'测试15-5_20170509_[2-16].cmt'))))
    return {selected,printedPoints:points,printReferenceOffset:response.request().postDataJSON().reference_offset_points,
      preservedLabels:after.records.length-3, sourceHashUnchanged:true}
  })
})
