import path from 'node:path'
import { copyFile, readFile, stat } from 'node:fs/promises'
import { runReplay } from './browser-support.mjs'

await runReplay('new-ui-verified.json', async context => {
  const {
    data, evidence, page, sourceDir, summary, step, assert, button, label, waitForSpectrumInk,
    openViewerPlotMenu, openViewerPlotAction, setViewerDisplayMode, call, navigate, openFile, canvas,
    samplePoint, sha, compact, activeData, exposure, placePointer, namedMenu, output,
  } = context

  async function fitWdt(page, scope) {
    return step('WDT point selection fit save reload', async () => {
      const raw = []
      for (const [point, wave] of [[101,250],[301,252],[601,255],[801,257]]) {
        assert.ok(await button(scope,'拟合曲线').isDisabled())
        await samplePoint(page,scope,'1,'+point)
        const read = await label(scope,'谱图同步读数').innerText()
        const pending = page.waitForResponse(r => r.url().endsWith('/line-points') && r.request().method()==='POST')
        await button(scope,'增加谱线').click()
        const result = await pending
        assert.equal(result.status(),201,await result.text())
        raw.push({point,wave,read, result:await result.json()})
      }
      await button(scope,'拟合曲线').click()
      const fit = page.getByRole('dialog',{name:'色散曲线',exact:true})
      await fit.waitFor()
      const invalid = await button(fit,'拟合曲线').isDisabled()
      for (let i=0;i<raw.length;i++) await label(fit,'谱线'+(i+1)+'波长（nm）').fill(String(raw[i].wave))
      const pending = page.waitForResponse(r=>r.url().endsWith('/calibrations/fit')&&r.request().method()==='POST')
      await button(fit,'拟合曲线').click()
      const response = await pending
      assert.equal(response.status(),201,await response.text())
      const result = await response.json()
      await fit.getByText('-24900.0',{exact:true}).waitFor()
      const results = await fit.locator('.dispersion-legacy-results').innerText()
      await page.screenshot({path:path.join(evidence,'new-wdt-fit.png')})
      await button(fit,'保存曲线').click()
      const save = page.getByRole('dialog',{name:'保存色散曲线',exact:true})
      await label(save,'色散曲线名称').fill('同一WDT定位验证')
      const saved = page.waitForResponse(r => r.url().includes('/save?name=')&&r.request().method()==='POST')
      await button(save,'保存').click()
      const confirmed = await saved
      assert.ok(confirmed.ok(),await confirmed.text())
      await fit.waitFor({ state:'hidden' })
      await page.reload()
      await navigate(page,'analysis-tests','色散曲线','[data-testid="dispersion-page"][data-view="curve"]')
      await scope.locator('.dispersion-task-list').getByRole('button',{name:'D13-1',exact:true}).first().click()
      await waitForSpectrumInk(scope)
      await scope.locator('.legacy-view-rail > header').first().click({button:'right'})
      await page.getByRole('menuitem',{name:'色散曲线版本管理',exact:true}).click()
      const history = page.getByRole('dialog',{name:'色散曲线版本管理',exact:true})
      const text = await history.innerText()
      assert.match(text,/同一WDT定位验证/)
      await button(history,'关闭色散曲线版本管理').click()
      return {points:raw,missingWavelengthDisabled:invalid,result:compact(result),results,afterReload:text}
    })
  }

  async function compareNav(page, scope, prefix) {
    for (const [verb, key] of [['下一 CCD','nextCCD'], ['下一条记录','nextBand'], ['上一条记录','prevBand'], ['上一 CCD','prevCCD']]) {
      await step(prefix+' '+key, async () => {
        const b = button(scope,prefix === 'WDT' ? verb.replace('下一条记录','下一谱带').replace('上一条记录','上一谱带') : verb)
        const before = await canvas(scope)
        await b.click()
        await waitForSpectrumInk(scope)
        return { before, after: await canvas(scope), state: await activeData(scope) }
      })
    }
  }
  async function interact(page, scope, prefix) {
    await step(prefix+' zoom y/x fit', async () => {
      const before = await canvas(scope)
      for (const tool of ['横向放大','纵向放大']) await button(scope,tool).click()
      const zoom = await canvas(scope)
      await button(scope,'适合图像').click()
      const fit = await canvas(scope)
      assert.notEqual(zoom.xEnd, before.xEnd)
      return { before, zoom, fit }
    })
    await step(prefix+' crosshair+ctrl freeze', async () => {
      const tool = button(scope,'十字线')
      if (await tool.getAttribute('aria-pressed') !== 'true') await tool.click()
      const read = () => label(scope, '谱图同步读数').innerText()
      await placePointer(page,scope,.3)
      const first = await read()
      await page.keyboard.down('Control')
      await placePointer(page,scope,.6)
      const frozen = await read()
      await page.keyboard.up('Control')
      await placePointer(page,scope,.7)
      const moved = await read()
      assert.equal(first,frozen)
      assert.notEqual(first,moved)
      return {first,frozen,moved}
    })
    await step(prefix+' plot context menu', async () => {
      const items = await namedMenu(await openViewerPlotMenu(scope))
      await page.keyboard.press('Escape')
      return items
    })
  }

  for (const [kind, base, title, selector, name] of [
    ['WDT','20141029_测试.wdt','色散曲线','dispersion-page','打开色散文件'],
    ['EDT','20141029_测试.edt','蒸发曲线','evaporation-spectrum-page','打开蒸发文件'],
    ['CDT','测试15-5_20170509_[2-16].cdt','谱图查看','spectrum-viewer-page','打开谱文件'],
    ['CMT','测试15-5_20170509_[2-16].cmt','谱图查看','spectrum-viewer-page','打开谱文件'],
  ]) {
    const only = process.argv.find(arg=>arg.startsWith('--only='))?.slice(7).split(',')
    if (only && !only.includes(kind)) continue
    if (kind!=='WDT' && summary.method.candidates) {
      const chosen = summary.method.candidates.find(m => m.name === (kind==='CDT' ? 'AgBSn最大值-20S' : '测试15-5'))
      await call(page,'/api/v1/methods/'+chosen.id+'/open',{})
      await page.reload()
      await page.getByTestId('workspace').waitFor()
      summary.files[kind] = { method:chosen.name }
    }
    const original = path.join(sourceDir,base)
    const copy = path.join(data,base)
    await copyFile(original, copy)
    const sourceHash = sha(await readFile(original))
    assert.equal(sha(await readFile(copy)),sourceHash)
    summary.files[kind] = { ...summary.files[kind], name:base, bytes:(await stat(copy)).size, sourceHash }
    const scope = page.getByTestId(selector)
    const imported = await step(kind+' open through UI', async () => {
      if (!(await scope.isVisible())) {
        await page.reload()
        await page.getByTestId('workspace').waitFor()
        const trigger = page.locator('[data-navigation-group=analysis-tests]')
        await trigger.focus()
        await trigger.press('ArrowRight')
        await page.getByRole('menuitem',{name:new RegExp('^'+title)}).click()
        try { await scope.waitFor() } catch (error) {
          await page.screenshot({path:path.join(output,'navigation-'+kind+'.png')})
          throw new Error(String(error)+' '+(await page.locator('body').innerText()).slice(0,1000))
        }
      }
      const result = await openFile(page,page,name,copy)
      assert.equal(result.source_sha256.toUpperCase(),sourceHash)
      summary.files[kind].reusedFirst = result.reused
      summary.files[kind].rows = result.record_ids.length
      if (kind==='WDT') {
        const row = scope.locator('.dispersion-task-list').getByRole('button',{name:'D13-1',exact:true}).first()
        await row.click()
      } else {
        await waitForSpectrumInk(scope,{id:'raw:'+ result.record_ids[0]})
      }
      const ink = await waitForSpectrumInk(scope)
      await page.screenshot({path:path.join(evidence, 'new-'+kind.toLowerCase()+'.png')})
      const first = result.records?.[0] ?? null
      return { first, ids:result.record_ids.slice(0,4), tasks:result.task_ids?.slice(0,4), state:await activeData(scope), ink, view:await canvas(scope) }
    })
    if (!imported) continue
    await compareNav(page,scope,kind)
    await interact(page,scope,kind)
    await step(kind+' locate CCD1 point101',async()=>{
      await samplePoint(page,scope,'1,101')
      return label(scope,'谱图同步读数').innerText()
    })
    if (kind==='WDT') await fitWdt(page,scope)
    if (kind==='CDT') {
      await step(kind+' old screenshot coordinate CCD2 point1065 band2', async () => {
        await button(scope,'下一条记录').click()
        await waitForSpectrumInk(scope,{id:'raw:'+imported.ids[1]})
        await samplePoint(page,scope,'2,1065')
        const read = await label(scope,'谱图同步读数').innerText()
        assert.match(read,/坐标：1065/)
        await page.screenshot({path:path.join(evidence,'new-cdt-ccd2-point1065.png')})
        await button(scope,'上一条记录').click()
        await waitForSpectrumInk(scope,{id:'raw:'+imported.ids[0]})
        await label(scope,'选择CCD').selectOption('0')
        return read
      })
      await step(kind+' single/multi', async () => {
        const before = await activeData(scope)
        await setViewerDisplayMode(scope,'single')
        const single = await activeData(scope)
        await waitForSpectrumInk(scope)
        await setViewerDisplayMode(scope,'multi')
        const multi = await activeData(scope)
        return {before,single,multi}
      })
    }
    if (kind==='CMT') {
      await step(kind+' original frames', async () => {
        await openViewerPlotAction(scope,'查看原始帧')
        const dialog = scope.getByRole('dialog',{name:'原始帧',exact:true})
        await dialog.waitFor()
        const text = (await dialog.innerText()).slice(0,420)
        const target = page.waitForResponse(r=>r.url().includes('detail=frame')&&r.url().includes('frame=0'))
        await button(dialog,'显示原始帧').click()
        const frame = await target
        assert.ok(frame.ok(),await frame.text())
        const result = await frame.json()
        await dialog.waitFor({state:'hidden'})
        await openViewerPlotAction(scope,'查看原始帧')
        await button(dialog,'返回区间均值').click()
        await dialog.waitFor({state:'hidden'})
        return {text, frame:{phase:result.frame_detail.phase, index:result.frame_detail.index,
          count:result.frame_detail.frame_count}, point101:result.frame_detail.ccd.points[100]}
      })
    }
    if (kind==='EDT' || kind==='CMT' || kind==='WDT') {
      await step(kind+' subset exposure', async () => {
        const before = await canvas(scope)
        const start = await label(scope,'曝光区间').inputValue()
        const after = await exposure(page,scope,3,5)
        const afterValue = await label(scope,'曝光区间').inputValue()
        return { before, after, start, afterValue, state:await activeData(scope) }
      })
    }
    if (kind==='EDT') {
      await step(kind+' stage integration/display', async () => {
        const menu = await openViewerPlotMenu(scope)
        const toggle = menu.getByRole('menuitemcheckbox',{name:'显示分时',exact:true})
        const wasEnabled = await toggle.getAttribute('aria-checked') === 'true'
        if (!wasEnabled) await toggle.click()
        else await page.keyboard.press('Escape')
        const side = scope.getByRole('complementary',{name:'分时数据'})
        await placePointer(page,scope,.3)
        await side.getByText('第1次积分强度',{exact:true}).waitFor()
        const before = (await side.innerText()).slice(0,1100)
        await placePointer(page,scope,.6)
        await side.getByText('第1次积分强度',{exact:true}).waitFor()
        const after = (await side.innerText()).slice(0,1100)
        await page.screenshot({path:path.join(evidence,'new-edt-time-series.png')})
        return { wasEnabled,before,after }
      })
    }
    if (kind==='EDT' || kind==='CMT' || kind==='CDT') {
      await step(kind+' F5 F6 UI requests',async()=>{
        const all = []
        for (const [name, key, correction] of [['校参考线','F5','reference'],['校正谱线','F6','all']]) {
          const tool = button(scope,name)
          await scope.locator('button[aria-label="'+name+'"]:enabled').waitFor()
          await tool.focus()
          const target = page.waitForResponse(r=>r.url().endsWith('/calibration')&&r.request().method()==='POST'&&r.request().postDataJSON().scope===correction,{timeout:9000})
          await page.keyboard.press(key)
          const r = await target
          const j = await r.json()
          all.push({key,status:r.status(),count:j.positions?.length,found:j.positions?.filter(p=>p.found===true).length,
            reference:j.positions?.find(p=>p.reference),error:j.detail})
        }
        return all
      })
      await step(kind+' physical CCD label test',async()=>{
        const select = label(scope,'选择CCD')
        await select.waitFor()
        const list = await select.locator('option').evaluateAll(nodes=>nodes.map(node=>[node.value,node.innerText]))
        const value = list.find(([,name])=>name==='CCD 4')
        if (!value) return {list}
        await select.selectOption(value[0])
        await waitForSpectrumInk(scope)
        const title = await scope.locator('.legacy-spectrum-banner').first().textContent()
        const read = await call(page, '/api/v1/spectra/'+encodeURIComponent('raw:'+imported.ids[0])+'?ccd='+value[0]+'&intensity_mode=legacy_2_0_2')
        return {list,selectedLabel:value[1],actualPhysicalCCD:read.ccd.index+1,title,readout:await activeData(scope)}
      })
    }
    await step(kind+' backend sampled values', async () => {
      const expected = JSON.parse(await readFile(path.join(evidence,'raw-points.json'),'utf8'))[kind]
      const comparisons = []
      for (const [rowIndex, rawId] of imported.ids.slice(0,2).entries()) {
        for (const ccd of [0,1]) {
          for (const subset of kind==='CDT' ? [false] : [false,true]) {
            const suffix = subset ? '&exposure_start=3&exposure_end=5' : ''
            const read = await call(page, '/api/v1/spectra/' + encodeURIComponent('raw:'+rawId) + '?ccd='+ccd+'&intensity_mode=legacy_2_0_2'+suffix)
            const samples = Object.entries(expected.rows[rowIndex].slots[ccd+1]).map(([point, val]) => {
              const datum = read.ccd.points[+point-1]
              const source = val[subset ? 'legacyAvg-3-5' : kind==='CDT' ? 'storedMean' : 'legacyAvg-all']
              return {point:+point,source,read:datum.value, wavelength:datum.wavelength_nm, absoluteDelta:Math.abs(datum.value-source)}
            })
            const maxAbsoluteDelta = Math.max(...samples.map(item=>item.absoluteDelta))
            assert.ok(maxAbsoluteDelta<=0.001,JSON.stringify(samples))
            comparisons.push({ rowIndex, band:read.band_id, ccd:ccd+1, subset, samples, pointCount:read.ccd.points.length, maxAbsoluteDelta })
          }
          if (kind==='CDT') continue
          const reference = expected.rows[rowIndex].slots[ccd+1]
          const rawFrame = await call(page, '/api/v1/spectra/' + encodeURIComponent('raw:'+rawId) + '?ccd='+ccd+'&detail=frame&phase=burn&frame=0')
          const samples = Object.entries(reference).map(([point,val])=>[Number(point),val.rawBurn[0],rawFrame.frame_detail.ccd.points[Number(point)-1].adc])
          assert.ok(samples.every(([,old,newer])=>old===newer))
          comparisons.push({rowIndex,band:rawFrame.band_id,ccd:ccd+1,rawFrame:1,phase:'burn',samples})
        }
      }
      return comparisons
    })
    await step(kind+' reopen through UI', async () => {
      const same = await openFile(page,page,name,copy)
      assert.equal(same.source_sha256.toUpperCase(),sourceHash)
      assert.equal(same.reused,true)
      assert.equal(same.record_ids.length, summary.files[kind].rows)
      await waitForSpectrumInk(scope, kind==='WDT' ? {} : {id:'raw:'+same.record_ids[0]})
      return { reused:same.reused, count:same.record_ids.length, state:await activeData(scope) }
    })
    summary.files[kind].sourceAfter = sha(await readFile(original))
    summary.files[kind].copyAfter = sha(await readFile(copy))
    assert.equal(summary.files[kind].sourceAfter,sourceHash)
    assert.equal(summary.files[kind].copyAfter,sourceHash)
  }
})
