import path from 'node:path'
import { spawnSync } from 'node:child_process'
import { copyFile, readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { runReplay } from './browser-support.mjs'

const scriptDirectory = path.dirname(fileURLToPath(import.meta.url))
await runReplay('overlay-turn-pdf.json', async context => {
  const {
    app, data, evidence, page, sourceDir, summary, step, assert, button, label, waitForSpectrumInk,
    setViewerDisplayMode, call, navigate, openFile, canvas, samplePoint, sha,
  } = context
  const name = '测试15-5_20170509_[2-16].cmt'
  const original = path.join(sourceDir,name)
  const staged = path.join(data,name)
  await copyFile(original,staged)
  const sourceHash = sha(await readFile(original))
  assert.equal(sha(await readFile(staged)),sourceHash)
  await navigate(page,'analysis-tests','谱图查看','[data-testid="spectrum-viewer-page"]')
  const scope=page.getByTestId('spectrum-viewer-page')
  const opened = await openFile(page,page,'打开谱文件',staged)
  assert.equal(opened.source_sha256.toUpperCase(),sourceHash)
  assert.equal(opened.record_ids.length,120)
  await waitForSpectrumInk(scope,{id:'raw:'+opened.record_ids[0]})
  const rows = scope.locator('.spectrum-record-row')
  await page.waitForFunction(()=>document.querySelectorAll('.spectrum-record-row').length===120)
  const row93 = rows.filter({has:page.getByRole('cell',{name:'93',exact:true})}).filter({has:button(page,'S0')})
  const row94 = rows.filter({has:page.getByRole('cell',{name:'94',exact:true})}).filter({has:button(page,'S1')})
  await row93.waitFor()
  const ids = [92,93].map(i=>'raw:'+opened.record_ids[i])
  const marker = label(scope,'谱图同步读数')
  await step('CMT same bands: Shift versus Control',async()=>{
    await row93.click()
    await waitForSpectrumInk(scope,{id:ids[0],lines:1})
    await button(scope,'多样查看').click()
    await page.getByText('当前只选定了单个记录，按住 Ctrl 点击其他记录可并列查看',{exact:true}).first().waitFor()
    assert.equal(await button(scope,'打印谱图').count(),0)
    await row94.click({modifiers:['Shift']})
    await waitForSpectrumInk(scope,{id:ids[1],lines:1})
    const shift = await canvas(scope)
    await row93.click()
    await waitForSpectrumInk(scope,{id:ids[0],lines:1})
    await row94.click({modifiers:['Control']})
    const ink = await waitForSpectrumInk(scope,{id:ids[0],lines:2})
    assert.ok(ink.curveIds.split(' ').includes(ids[1]))
    const multi=scope.getByRole('region',{name:'多样品同点强度'})
    await multi.waitFor()
    await button(scope,'多样查看').click()
    await waitForSpectrumInk(scope,{id:ids[0],lines:2})
    await samplePoint(page,scope,'1,101')
    await page.waitForFunction(()=>[...document.querySelectorAll('.legacy-multi-point-table tbody tr')].some(row=>row.cells[0].textContent==='93'&&row.cells[3].textContent.trim()!==''))
    const displayed = await multi.locator('tbody tr').evaluateAll(nodes=>nodes.map(row=>[...row.cells].map(c=>c.innerText)))
    const entries = displayed.filter(row=>row[3].trim())
    const rowIndex = displayed.findIndex(row=>row[0]==='93')
    await multi.locator('tbody tr').nth(rowIndex).scrollIntoViewIfNeeded()
    await page.getByText('当前只选定了单个记录，按住 Ctrl 点击其他记录可并列查看',{exact:true}).first().waitFor({state:'hidden',timeout:10000})
    await page.screenshot({path:path.join(evidence,'new-cmt-overlay-93-94.png')})
    const readouts = []
    for (const id of ids) {
      const spectrum = await call(page,'/api/v1/spectra/'+encodeURIComponent(id)+'?ccd=0&exposure_start=1&exposure_end=15&intensity_mode=legacy_2_0_2')
      readouts.push({sample:spectrum.sample_name,band:spectrum.band_id,sampleNo:spectrum.sample_no,point101:spectrum.ccd.points[100].value,angle:spectrum.angle_deg})
    }
    assert.equal(entries.length,2)
    assert.equal(displayed.length,120)
    for(const value of readouts) {
      const displayed=entries.find(row=>Number(row[0])===value.band)
      assert.equal(displayed[1],value.sample)
      assert.ok(Math.abs(Number(displayed[3])-value.point101)<1e-6,JSON.stringify(entries))
    }
    return {shift,control:ink,entries,tableRows:displayed.length,readouts,coordinate:await marker.innerText(),multiPrintButtonPresent:false}
  })
  await step('CMT actual PDF and single/multi gate',async()=>{
    await setViewerDisplayMode(scope,'single')
    await row93.click()
    await waitForSpectrumInk(scope,{id:ids[0],lines:1})
    const print = button(scope,'打印谱图')
    await print.click()
    const dialog=page.getByRole('dialog',{name:'显示与打印'})
    await label(dialog,'CCD 打印范围').selectOption('ccd')
    await label(dialog,'CCD 打印内容').selectOption('grayscale,curve')
    await label(dialog,'CCD 打印纸型').selectOption('A3')
    const next = page.waitForEvent('download')
    const responsePromise = page.waitForResponse(r=>r.url().endsWith('/print-pdf'))
    await button(dialog,'保存谱图 PDF').click()
    const response = await responsePromise
    assert.ok(response.ok(),await response.text())
    const headers = await response.allHeaders()
    const file = await next
    const raw = await readFile(await file.path())
    assert.equal(raw.subarray(0,5).toString(),'%PDF-')
    assert.equal(sha(raw),headers['x-content-sha256'].toUpperCase())
    assert.equal(+headers['x-curve-count'],1)
    assert.equal(+headers['x-visible-point-count'],2048)
    const saved=path.join(evidence,'new-cmt-S0-ccd1.pdf')
    await file.saveAs(saved)
    await button(dialog,'关闭显示与打印').click()
    await setViewerDisplayMode(scope,'multi')
    assert.equal(await button(scope,'打印谱图').count(),0)
    return {filename:path.basename(saved),request:response.request().postDataJSON(),bytes:raw.length,
      curveCount:+headers['x-curve-count'],pointCount:+headers['x-visible-point-count'],sha256:sha(raw),
      multiPrintButtonPresent:false}
  })
  const group='raw:'+opened.source_sha256
  await step('CMT unannotated same file has no angle',async()=>{
    const list=await call(page,'/api/v1/spectra/records?group='+encodeURIComponent(group)+'&kind=raw&limit=200')
    assert.equal(list.length,120)
    assert.ok(list.every(record=>record.angle_deg==null))
    for(const angle of [17,4]) {
      const found=await call(page,'/api/v1/spectra/records?group='+encodeURIComponent(group)+'&kind=raw&limit=200&angle_deg='+angle)
      assert.equal(found.length,0)
    }
    await scope.locator('.legacy-view-rail > header').first().click({button:'right'})
    await page.getByRole('menuitem',{name:'选择谱文件',exact:true}).click()
    const dialog=scope.getByRole('dialog',{name:'选择谱文件'})
    const filter=label(dialog,'检索转角')
    await filter.fill('17')
    await label(dialog,'当前谱文件').getByRole('option',{name:'尚无谱文件',exact:true}).waitFor({state:'attached'})
    await page.screenshot({path:path.join(evidence,'new-cmt-no-angle-17.png')})
    await filter.fill('')
    await label(dialog,'当前谱文件').locator('option').filter({ hasText: name }).waitFor({state:'attached'})
    await button(dialog,'关闭选择谱文件').click()
    return { total:list.length, angles:[...new Set(list.map(record=>record.angle_deg??null))], tryAngle17:0, tryAngle4:0 }
  })
  await step('CMT test annotations from the same raw records',async()=>{
    const result = spawnSync(process.env.GEOSPECTRUM_PYTHON || 'python',[path.join(scriptDirectory,'tag_angles.py'),data,opened.source_sha256],
      {cwd:app,windowsHide:true,encoding:'utf8'})
    assert.equal(result.status,0,result.stderr)
    const stagedMetadata=JSON.parse(result.stdout)
    const select = async (angle,expected) => {
      await waitForSpectrumInk(scope)
      await scope.locator('.legacy-view-rail > header').first().click({button:'right'})
      await page.getByRole('menuitem',{name:'选择谱文件',exact:true}).click()
      const dialog=scope.getByRole('dialog',{name:'选择谱文件'})
      const filter=label(dialog,'检索转角')
      await filter.fill(String(angle))
      await label(dialog,'当前谱文件').locator('option').filter({hasText:name+' · 1 条'}).waitFor({state:'attached'})
      await waitForSpectrumInk(scope,{id:expected})
      const response=await call(page,'/api/v1/spectra/'+encodeURIComponent(expected)+'?ccd=0&intensity_mode=legacy_2_0_2')
      assert.equal(response.angle_deg,angle)
      assert.equal(response.source_sha256,opened.source_sha256)
      assert.equal(await rows.count(),1)
      await page.getByText(/^谱图 PDF 已保存/).first().waitFor({state:'hidden',timeout:10000})
      await page.screenshot({path:path.join(evidence,'new-cmt-test-angle-'+angle+'.png')})
      await button(dialog,'关闭选择谱文件').click()
      return {angle,band:response.band_id,sample:response.sample_name,points:response.ccd.points.length,point101:response.ccd.points[100].value}
    }
    const measured=await select(17,ids[0])
    const measured2=await select(4,ids[1])
    const annotatedFiles=await call(page,'/api/v1/spectra/files?kind=raw&query='+opened.source_sha256)
    assert.equal(annotatedFiles[0].record_count,120)
    return {method:summary.method.selected,stage:'test-only isolated SQLite metadata labels; original CMT ADC payload and source files unchanged',
      stagedMetadata,filters:[measured,measured2]}
  })
  assert.equal(sha(await readFile(staged)),sourceHash)
  assert.equal(sha(await readFile(original)),sourceHash)
  summary.files.CMT={sourceHash, originalUnchanged:true, stagedOriginalUnchanged:true, count:120}
})
