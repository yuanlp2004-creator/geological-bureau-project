import assert from 'node:assert/strict'

// Recalculation now stands alone; its completed batch must still be exportable.
export async function checkPostprocessing(page, checks) {
  await page.evaluate(async () => {
    const React=(await import('/node_modules/.vite/deps/react.js')).default
    const {createRoot}=(await import('/node_modules/.vite/deps/react-dom_client.js')).default
    const {PostProcessingPage}=await import('/src/pages/postprocessing/PostProcessingPage.tsx')
    const {api}=await import('/src/api/index.ts')
    const host=document.createElement('div');host.id='postprocessing-test'
    host.style.cssText='position:fixed;inset:0;z-index:99999;overflow:auto;background:white'
    document.body.append(host)
    const root=createRoot(host), originals={...api}
    const state=window.__postprocessing={api,originals,host,root,forbiddenCalls:0}
    const points=[1,2,3,4,5].map(value=>({
      point_index:value-1,name:'STD-'+value,active:true,standard_value:value,
      adjusted_intensity:value*100,original_intensity:value*100
    }))
    const curve=(id,method_version_id)=>({id,method_version_id,line_id:'L1',
      calculation_profile:'legacy_2_0_2',fit_mode:'linear',coordinate_type:'normal',element:'Cu',wavelength_nm:324.75})
    const detail=(id,draft={})=>({element:'Cu',wavelength_nm:324.75,unit:'%',snapshot:{
      ...curve(id,id===8?7:9),points,chart:[],diagnostics:{points:[]},fit:{},...draft
    }})
    const batch={id:'fixed-batch',status:'completed',input_sha256:'batchhash',result:{sources:[]}}
    Object.assign(api,{
      postprocessingEdtRecords:async()=>{window.__postprocessing.forbiddenCalls++;return {records:[]}},
      postprocessingConversions:async()=>{window.__postprocessing.forbiddenCalls++;return {runs:[]}},
      postprocessingRecalculations:async()=>{
        if (!state.deferHistory) return {runs:[]}
        state.deferHistory=false
        await new Promise(resolve=>{state.resolveHistory=resolve})
        return {runs:[{id:'outdated-history',status:'blocked'}]}
      },
      postprocessingRecalculationCurve:async(_token,id)=>{
        if(id===10) await new Promise(resolve=>{state.resolveOldCurve=resolve})
        return detail(id)
      },
      fitPostprocessingRecalculationCurve:async(_token,id,draft)=>{
        if (draft.fit_mode==='cubic') await new Promise(resolve=>{state.resolveFit=resolve})
        return detail(id,draft)
      },
      postprocessingRecalculationOptions:async()=>({
        methods:[7,9].map(id=>({method_version_id:id,method_id:1,name:'test',version:id,legacy_modified_at:'2024-01-01'})),
        sources:[{id:'sample:77',kind:'sample',label:'SOURCE-77',source_sha256:'hash77',method_version_id:7},
          {id:'sample:88',kind:'sample',label:'SOURCE-88',source_sha256:'hash88',method_version_id:9},
          {id:'result:2',kind:'result',label:'OLD-PDT',format:'pdt',pdt_versions:[7,9],measure_time:'2023-09-01'}],
        curve_snapshots:[curve(8,7),curve(10,9)]
      }),
      recalculatePostprocessing:async(_token,payload)=>{
        window.__postprocessing.recalculation=payload
        api.postprocessingRecalculations=async()=>({runs:[batch]});return batch
      },
      exportPostprocessing:async(_token,payload)=>{window.__postprocessing.exportPayload=payload;return {status:'completed'}}
    })
    const onToast=message=>{state.toast=message}
    window.__postprocessing.renderView=(view,active=true)=>root.render(React.createElement(PostProcessingPage,{
      token:sessionStorage.getItem('geospectrum.token'),view,active,userId:'postprocessing-test',
      permissionsKey:'test',methodVersionId:7,registerDirtyGuard:()=>()=>{},
      canWrite:true,canExecute:true,canExport:true,onToast
    }))
    window.__postprocessing.renderView('recalculate')
  })
  const host=page.locator('#postprocessing-test')
  const setup=host.getByRole('button',{name:/^重算设置/})
  const dialog=host.getByRole('dialog',{name:'重算设置'})
  const version=dialog.getByLabel('方法版本',{exact:true})
  const curve=host.getByLabel('重算谱线和曲线版本')
  const mode=host.getByLabel('拟合方式')
  await mode.selectOption('cubic')
  await page.waitForFunction(()=>!!window.__postprocessing.resolveFit)
  await page.evaluate(()=>window.__postprocessing.renderView('recalculate',false))
  await mode.waitFor({state:'detached'})
  await page.evaluate(()=>window.__postprocessing.renderView('recalculate'))
  await mode.selectOption('quadratic')
  await page.waitForFunction(()=>window.__postprocessing.toast==='重算草稿已拟合')
  await page.evaluate(()=>{window.__postprocessing.deferHistory=true})
  const refresh=host.getByRole('button',{name:'刷新数据',exact:true})
  await refresh.click()
  await page.waitForFunction(()=>!!window.__postprocessing.resolveHistory)
  await refresh.click()
  assert.equal(await host.getByText('旧记录区间查看与 EDT 转换',{exact:true}).count(),0)
  assert.equal(await host.getByRole('button',{name:'打开蒸发摄谱文件',exact:true}).count(),0)
  await setup.click()
  await dialog.getByText('OLD-PDT',{exact:true}).click()
  assert.equal(await version.inputValue(),'7')
  assert.equal(await dialog.locator('.postprocessing-choice-list.curves input').isChecked(),true)
  const confirm=dialog.getByRole('checkbox',{name:/允许重算较旧 PDT/})
  await confirm.check()
  await page.evaluate(async()=>{
    window.__postprocessing.resolveHistory()
    window.__postprocessing.resolveFit()
    await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))
  })
  assert.equal(await confirm.isChecked(),true)
  assert.equal(await host.locator('.postprocessing-run').count(),0)
  await version.selectOption('9')
  await page.waitForFunction(()=>!!window.__postprocessing.resolveOldCurve)
  assert.equal(await confirm.isChecked(),false)
  await version.selectOption('7')
  assert.equal(await confirm.isChecked(),false)
  await dialog.getByText('OLD-PDT',{exact:true}).click()
  await dialog.locator('.postprocessing-choice-list.sources input').first().check()
  const otherSample=dialog.getByRole('checkbox',{name:/SOURCE-88/})
  await otherSample.check()
  await dialog.getByText('所选样品来自不同方法版本，请分开重算',{exact:true}).waitFor()
  assert.equal(await dialog.locator('.postprocessing-choice-list.curves input').count(),0)
  await otherSample.uncheck()
  await host.locator('.postprocessing-choice-list.curves input').check()
  await dialog.getByRole('button',{name:'确定',exact:true}).click()
  await curve.waitFor()
  assert.equal(await setup.evaluate(button=>document.activeElement===button),true)
  await page.evaluate(async()=>{
    window.__postprocessing.resolveOldCurve()
    await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))
  })
  assert.equal(await curve.inputValue(),'8')
  assert.equal(await mode.inputValue(),'quadratic')
  await host.getByRole('button',{name:'执行精确重算',exact:true}).click()
  await page.waitForFunction(()=>!!window.__postprocessing.recalculation)
  assert.deepEqual(await page.evaluate(()=>window.__postprocessing.recalculation.source_record_ids),['sample:77'])
  const payload=await page.evaluate(()=>window.__postprocessing.recalculation)
  assert.deepEqual(payload.curve_snapshot_ids,[8])
  assert.equal(payload.method_version_id,7)
  assert.equal(payload.curve_drafts[8].fit_mode,'quadratic')
  assert.equal(payload.allow_older_method,undefined)
  await host.locator('.postprocessing-run').filter({hasText:'fixed-batch'}).waitFor({state:'attached'})
  await page.evaluate(()=>window.__postprocessing.renderView('intensity'))
  assert.equal(await host.getByLabel('矩阵输出来源').inputValue(),'recalc:fixed-batch')
  await host.getByLabel('矩阵输出来源').selectOption('recalc:fixed-batch')
  await host.getByLabel('输出目录',{exact:true}).fill('C:/Exports')
  await host.getByRole('button',{name:'导出数据',exact:true}).click()
  await page.waitForFunction(()=>!!window.__postprocessing.exportPayload)
  assert.deepEqual(await page.evaluate(()=>window.__postprocessing.exportPayload.record_ids),['recalc:fixed-batch'])
  assert.equal(await page.evaluate(()=>window.__postprocessing.forbiddenCalls),0)
  await page.evaluate(()=>{
    const state=window.__postprocessing;state.root.unmount();Object.assign(state.api,state.originals);state.host.remove();delete window.__postprocessing
  })
  checks.push('method switching cancels outdated snapshots, preserves curve drafts and requires fresh PDT confirmation')
  checks.push('delayed refresh and fit responses cannot replace newer history, curve drafts or PDT confirmation')
  checks.push('recalculation has no EDT UI or data loading; selected exact-version batch remains exportable')
}
