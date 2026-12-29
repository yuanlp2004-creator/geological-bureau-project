import { runPageAction } from '../../layout/runPageAction'
import { useEffect, useLayoutEffect, useMemo, useState, useSyncExternalStore } from 'react'
import { ApiError, request } from '../../api/client'
import type { AnalysisOptions } from '../../api/analysis'
import { printStatusMessage } from '../../components/PrintExportPanel'
import { feedbackError } from '../../layout/feedback'
import {saveFile} from '../../platform/files'
import { Download, FileText, Printer } from 'lucide-react'

export type IntensityOutputOptions = NonNullable<AnalysisOptions['intensity_output_defaults']>
export type IntensityOutputFile = { filename: string; content_base64: string; media_type: string }
type IntensityOutputResult = {
  files: IntensityOutputFile[]
  method_draft?: { latest_version: number }
  print_job?: { status: string } | null
}

export const initialIntensityOutputOptions: IntensityOutputOptions = {
  save_intensity: true, print_intensity: false, print_to_text: false, save_positions: false,
}

export function requestIntensityOutput(token: string, runId: number, options: IntensityOutputOptions, timeoutMs?: number) {
  return request<IntensityOutputResult>(`/api/v1/analyses/runs/${runId}/intensity-output`, {
    method: 'POST', timeoutMs: timeoutMs ?? (options.print_intensity ? 300_000 : undefined),
    headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify(options),
  })
}

// Keep a submitted operation locked across page changes until it settles.
// A new visit may observe the lock, but must not process the old receipt.
const pendingOutputs = new Set<string>()
const listeners = new Set<() => void>()
function subscribe(listener: () => void) {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

export function useIntensityOperation(token: string, source: number | string, visible = true) {
  const key = JSON.stringify([token, source])
  const busy = useSyncExternalStore(subscribe, () => pendingOutputs.has(key))
  const visit = useMemo(() => ({ active: false }), [key, visible])
  useLayoutEffect(() => {
    visit.active = visible
    return () => { visit.active = false }
  }, [visit, visible])
  const isCurrent = () => visit.active
  const runOperation = async (operation: () => Promise<void>) => {
    if (!isCurrent() || pendingOutputs.has(key)) return
    pendingOutputs.add(key)
    listeners.forEach(notify => notify())
    try {
      await operation()
    } finally {
      pendingOutputs.delete(key)
      listeners.forEach(notify => notify())
    }
  }
  return { busy, isCurrent, runOperation }
}

export function intensityReceipt(result: IntensityOutputResult, options: IntensityOutputOptions) {
  const notices: string[] = []
  if (options.print_intensity) notices.push(printStatusMessage(result.print_job?.status))
  if (result.method_draft) notices.push(`位置已保存为方法草稿 v${result.method_draft.latest_version}`)
  // The print PDF is a spooler input, independent of the selected data files.
  const files = result.files.filter(file => file.media_type !== 'application/pdf')
  return { files, total: files.length, saved: 0, cancelled: 0, notices }
}

export function receiptMessage(receipt: ReturnType<typeof intensityReceipt>) {
  const { notices, total, saved, cancelled } = receipt
  const messages = [...notices]
  if (total) messages.push(`共 ${total} 个文件，已保存 ${saved} 个` + (cancelled ? `，已取消保存 ${cancelled} 个` : ''))
  return messages.join('。') || '未生成输出文件'
}

export function outputUncertain(error: unknown) {
  return error instanceof ApiError && (error.code === 'request_outcome_unknown' || error.status >= 500)
}

export function intensityFailure(error: unknown, printing: boolean) {
  const message = feedbackError(error, '强度输出失败')
  return printing ? `${printStatusMessage(outputUncertain(error) ? undefined : 'failed')}。${message}` : message
}

export function saveIntensityFile(file: IntensityOutputFile, isCurrent: () => boolean) {
  const bytes = Uint8Array.from(atob(file.content_base64), char => char.charCodeAt(0))
  return saveFile(new Blob([bytes], { type: file.media_type }), file.filename, isCurrent)
}

export function saveIntensityDefaults(token: string, options: IntensityOutputOptions) {
  return request<IntensityOutputOptions>('/api/v1/analyses/intensity-output/defaults', {
    method: 'PUT', headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify(options),
  })
}

export function IntensityOutput({token,runId,defaults,canPrint,canSaveMethod,canExecute,allowPositionOutput=true,presentation='analysis',disabled=false,onBusyChange,onToast}: {
  token:string;runId:number;defaults?:IntensityOutputOptions;canPrint:boolean;canSaveMethod:boolean;canExecute:boolean;allowPositionOutput?:boolean;presentation?:'analysis'|'report';disabled?:boolean;onBusyChange?:(busy:boolean)=>void;onToast:(text:string)=>void
}) {
  const [options,setOptions]=useState(initialIntensityOutputOptions)
  const { busy, isCurrent, runOperation } = useIntensityOperation(token, runId)
  useEffect(() => {if(defaults)setOptions({...defaults,print_intensity:defaults.print_intensity&&canPrint,save_positions:defaults.save_positions&&canSaveMethod&&allowPositionOutput})},[defaults,canPrint,canSaveMethod,allowPositionOutput])
  useEffect(() => {onBusyChange?.(busy)},[busy,onBusyChange])
  useEffect(() => () => {onBusyChange?.(false)},[onBusyChange])
  const output=async (selected=options) => {
    if(busy||disabled)return
    return runOperation(async () => {
      let receipt
      try {
        receipt = intensityReceipt(await requestIntensityOutput(token,runId,selected), selected)
      } catch (error) {
        if (isCurrent()) onToast(intensityFailure(error, selected.print_intensity))
        return
      }
      for (const file of receipt.files) {
        if (!isCurrent()) return
        try {
          if (await saveIntensityFile(file, isCurrent)) receipt.saved++
          else receipt.cancelled++
        } catch (error) {
          receipt.notices.push(`${file.filename} 保存失败，${feedbackError(error, '请检查目标目录')}`)
        }
      }
      if (isCurrent()) onToast(receiptMessage(receipt))
    })
  }
  const choices=<><div className="analysis-actions">
    {([['save_intensity','保存强度文件'],['print_intensity','打印强度'],['print_to_text','强度到文本'],['save_positions','保存校正波长']] as const).filter(([key])=>allowPositionOutput||key!=='save_positions').map(([key,label]) =>
      <label className="checkbox-row" key={key}><input type="checkbox" checked={options[key]} disabled={busy || key==='print_intensity'&&!canPrint || key==='save_positions'&&!canSaveMethod}
        onChange={e=>setOptions({...options,[key]:e.target.checked})}/>{label}</label>)}
    <button className="primary-button" disabled={busy || disabled || !Object.values(options).some(Boolean)} onClick={()=>void output()}>执行所选输出</button>
    <button className="secondary-button" disabled={busy || disabled || !canExecute} onClick={() =>
      void runOperation(() => runPageAction(onToast, '默认选项保存失败',
        () => saveIntensityDefaults(token, options),
        () => onToast('强度输出默认选项已保存'), { isCurrent }))
    }>保存为默认</button></div><small>按样品和重复次数列出峰值与背景。强度文件保存为新版 .pdt{allowPositionOutput?'，校正位置保存为待审核的方法草稿':''}。</small></>
  if(presentation==='report')return <section className="surface report-export intensity-export">
    <div className="surface-heading"><h2>格式与输出</h2><Download size={18}/></div>
    <p className="intensity-output-note">导出或打印当前批次的完整强度表，保存位置在输出时选择。打印使用系统设置中的默认打印机。</p>
    <div className="report-format-actions">
      <button className="secondary-button" disabled={busy||disabled} onClick={()=>void output({save_intensity:false,print_intensity:false,print_to_text:true,save_positions:false})}><FileText size={15}/>文本</button>
      <button className="secondary-button" disabled={busy||disabled||!canPrint} onClick={()=>void output({save_intensity:false,print_intensity:true,print_to_text:false,save_positions:false})}><Printer size={15}/>打印</button>
    </div>
    <section className="intensity-more-options"><h3>强度文件与输出默认设置</h3>
      <p className="intensity-output-note">新版 .pdt 包含 JSON 强度快照、方法和计算信息，需用新版软件打开。</p>{choices}
    </section>
  </section>
  return <section className="surface"><h3>分析强度输出</h3>{choices}</section>
}
