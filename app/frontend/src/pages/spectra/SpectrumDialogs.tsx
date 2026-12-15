import { useState } from 'react'
import type { useSpectrumCatalog } from './useSpectrumCatalog'
import type { useSpectrumViewport } from './useSpectrumViewport'
import { ViewerDialog } from './ViewerDialog'

type FileDialogProps = {
  picker: ReturnType<typeof useSpectrumCatalog>['filePicker']
  busy: boolean
  recordLocked: boolean
  changeFile: (group: string) => void
  onClose: () => void
}

export function SpectrumFileDialog({ picker, busy, recordLocked, changeFile, onClose }: FileDialogProps) {
  const { currentGroup, files: groups, missing: requestedGroupMissing, fileNames, filters, changeFilters } = picker
  const { sourceKind, search, angleFilter } = filters
  return <ViewerDialog width={640} title="选择谱文件" onClose={onClose}>
    <div className="viewer-dialog-fields spectrum-file-fields">
        <label>谱文件<select aria-label="当前谱文件" value={currentGroup} disabled={busy||recordLocked} onChange={event=>{
          if(event.target.value===currentGroup)return
          changeFile(event.target.value)
          onClose()
        }}>
          {requestedGroupMissing ? <option value="" disabled>{busy ? '正在读取谱图' : '所选谱图已不可用'}</option>
            : !groups.length && <option value="">尚无谱文件</option>}
          {groups.map((item,index)=><option key={item.key} value={item.key}>{item.task_name||fileNames[item.source_sha256]||item.source_filename||`${item.format.toUpperCase()} 文件 ${index + 1}`} · {item.record_count} 条</option>)}
        </select></label>
        <label>来源<select aria-label="谱图来源" value={sourceKind} disabled={busy} onChange={event=>{changeFilters({ sourceKind: event.target.value })}}>
          <option value="all">全部</option><option value="raw">原始谱图</option><option value="result">旧结果</option><option value="sample">新采集样品</option>
        </select></label>
        <label>检索<input aria-label="检索谱图" value={search} onChange={event=>{changeFilters({ search: event.target.value })}}/></label>
        <label>转角<input aria-label="检索转角" value={angleFilter==='all'?'':angleFilter} onChange={event=>{changeFilters({ angleFilter: event.target.value || 'all' })}}/></label></div>
  </ViewerDialog>
}

export type SpectrumPrintSettings = {
  printScope: 'visible' | 'ccd'
  printLayers: Array<'curve' | 'grayscale'>
  printScale: 'fit_long' | 'fit_short' | 'ccd_10x'
  printPaper: 'A4' | 'A3' | 'Letter'
}

type PrintDialogProps = Pick<ReturnType<typeof useSpectrumViewport>, 'screenProfileId' | 'screenProfiles' | 'setScreenProfileId'> & {
  open: boolean
  raw: boolean
  disabled: boolean
  onPrint: (settings: SpectrumPrintSettings) => void
  onClose: () => void
}

// Keep the last paper and scaling choices for the lifetime of this viewer.
export function SpectrumPrintDialog({ open, raw, disabled, screenProfileId, screenProfiles, setScreenProfileId, onPrint, onClose }: PrintDialogProps) {
  const [printScope, setPrintScope] = useState<'visible' | 'ccd'>('visible')
  const [printLayers, setPrintLayers] = useState<Array<'curve' | 'grayscale'>>(['curve'])
  const [printScale, setPrintScale] = useState<'fit_long' | 'fit_short' | 'ccd_10x'>('fit_long')
  const [printPaper, setPrintPaper] = useState<'A4' | 'A3' | 'Letter'>('A4')
  if (!open) return null
  return <ViewerDialog width={540} title="显示与打印" onClose={onClose}>
    <div className="viewer-dialog-fields spectrum-print-fields">
      {raw&&<label>屏幕比例档案<select aria-label="屏幕比例档案" value={screenProfileId} onChange={event=>setScreenProfileId(Number(event.target.value))}>{screenProfiles.map(profile=><option key={profile.id} value={profile.id}>{profile.name} · {profile.screen_width_mm} mm / {profile.screen_resolution_px} px</option>)}</select></label>}
      <label>打印范围<select aria-label="CCD 打印范围" value={printScope} disabled={!raw} onChange={event=>setPrintScope(event.target.value as typeof printScope)}><option value="visible">当前图像</option><option value="ccd">当前 CCD</option></select></label>
      <label>打印内容<select aria-label="CCD 打印内容" value={printLayers.join(',')} disabled={!raw} onChange={event=>setPrintLayers(event.target.value.split(',') as typeof printLayers)}><option value="curve">峰形</option><option value="grayscale">灰度谱带</option><option value="grayscale,curve">灰度与峰形</option></select></label>
      <label>打印比例<select aria-label="CCD 打印比例" value={printScale} disabled={!raw} onChange={event=>setPrintScale(event.target.value as typeof printScale)}><option value="fit_long">纸张宽边</option><option value="fit_short">纸张窄边</option><option value="ccd_10x">十倍 CCD</option></select></label>
      <label>纸型<select aria-label="CCD 打印纸型" value={printPaper} onChange={event=>setPrintPaper(event.target.value as typeof printPaper)}><option>A4</option><option>A3</option><option>Letter</option></select></label>
    </div>
    <div className="viewer-dialog-actions"><button className="primary-button" disabled={disabled} onClick={()=>onPrint({ printScope, printLayers, printScale, printPaper })}>保存谱图 PDF</button></div>
  </ViewerDialog>
}
