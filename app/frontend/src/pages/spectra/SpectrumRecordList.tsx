import { Fragment, memo, useEffect, useMemo, useState } from 'react'
import { SampleNumber } from '../../components/SampleCompensation'
import { sampleNumberLabel } from '../../components/sampleNumberLabel'
import { ApiError, type SpectrumRecordSummary } from '../../api'
import { spectrumViewerApi, type SpectrumConcentrationPreview } from '../../api/spectrumViewer'
import { ConcentrationValues, previewErrors } from '../../components/ConcentrationValues'
import { formatSpectrumTime } from '../../components/dateFormat'
import { SpectroscopyToolButton } from '../../components/SpectroscopyToolButton'
import { RowSelectionArrow } from '../../components/RowSelectionArrow'

type Props = {
 bandStorageMode?: string
 token: string
 listRevision: number
 currentMethodVersionId?: number | null
 visibleRecords:SpectrumRecordSummary[]; selectedId:string|null; displayIds:string[]
 selectRecord:(record:SpectrumRecordSummary,additive?:boolean,range?:boolean)=>void; recordLocked:boolean
 evaporation:boolean; loadMulti?:()=>void; canLockRecords:boolean; toggleLock:()=>void; onHide:()=>void
 onEditSampleNumbers?:()=>void
 onClearSampleNumbers?:()=>void
 onContextMenu: React.MouseEventHandler<HTMLElement>
}

function RecordConcentrations({ token, recordId }: { token: string; recordId: string }) {
 const [preview, setPreview] = useState<SpectrumConcentrationPreview | { error: string; reason: string }>()
 useEffect(() => {
   const controller = new AbortController()
   setPreview(undefined)
   spectrumViewerApi.spectrumConcentrations(token, recordId, controller.signal).then(result => {
     if (!Array.isArray(result?.rows)) throw new Error('浓度数据格式异常')
     if (!controller.signal.aborted) setPreview(result)
   }).catch(error => {
     if (controller.signal.aborted) return
     const code = error instanceof ApiError ? error.code : undefined
     const reason = error instanceof TypeError ? '无法连接本地服务' : error instanceof Error ? error.message : '无法读取浓度'
     setPreview({ error: previewErrors[code ?? ''] ?? '请求失败', reason: `${reason}，请刷新重试` })
   })
   return () => controller.abort()
 }, [token, recordId])

 if (!preview) return <span role="status" aria-label="正在计算浓度">…</span>
 if ('error' in preview) return <span role="status" className="spectrum-concentration-error"
   title={preview.reason} aria-label={`${preview.error}，${preview.reason}`}>{preview.error}</span>
 return <ConcentrationValues preview={preview} />
}

const hasConcentrationPreview = (record: SpectrumRecordSummary) =>
  record.task_kind === 'sample' || record.format === 'cdt' || record.format === 'cmt'

const RecordRow = memo(function RecordRow({ record, index, selected, listed, locked, band, expanded, toggle }: {
  record: SpectrumRecordSummary; index: number; selected: boolean; listed: boolean; locked: boolean
  band: boolean; expanded: boolean; toggle: (id: string | null) => void
}) {
  const recordNumber = record.band_id ?? record.record_index
  const label = sampleNumberLabel(record.sample_name, record)
  const panelId = `spectrum-concentrations-${record.id}`
  return <tr aria-selected={listed} aria-current={selected} className="spectrum-record-row"
    title={band?undefined:'单击查看，Shift 连选，Ctrl 逐条叠加'} data-index={index}>
    <td className="row-indicator">{selected && <RowSelectionArrow />}</td>
    {!band&&<td>{recordNumber}</td>}
    <td><button disabled={locked && !selected} title={record.band_name||label||record.id}
      aria-label={!band&&!record.sample_name ? `记录 ${recordNumber}` : undefined}
     >{band ? record.band_name || record.sample_name || record.id :
       <SampleNumber notice={record.compensation_notice}>{label}</SampleNumber>}</button></td>
    {!band&&<td className="spectrum-concentration-toggle">{hasConcentrationPreview(record) &&
      <button type="button" aria-label={`记录 ${recordNumber} 的元素浓度`} aria-expanded={expanded}
        aria-controls={expanded ? panelId : undefined} title="按记录估算元素浓度，查看时的临时移线仅用于观察" onClick={event => {
          event.stopPropagation()
          toggle(expanded ? null : record.id)
        }} />}</td>}
   </tr>
})

export function SpectrumRecordList(p:Props) {
 const [expandedId, setExpandedId] = useState<string | null>(null)
 const selected=p.visibleRecords.find(item=>item.id===p.selectedId)
 const dispersion=selected?.format==='wdt'||selected?.format==='dispersion'
 const evaporation=p.evaporation||selected?.format==='edt'||selected?.task_kind==='evaporation'
 const band=dispersion||evaporation
 const rows = useMemo(() => p.visibleRecords.map((record, index) => (
   <Fragment key={record.id}><RecordRow record={record} index={index} listed={false}
     band={band} selected={false} locked={p.recordLocked} expanded={false} toggle={setExpandedId}/></Fragment>
 )), [p.visibleRecords, band, p.recordLocked])
 const listed = new Set(p.displayIds)
 const title=dispersion?'色散文件':evaporation?'蒸发文件'
  :p.bandStorageMode==='averaged'?'均值样品'
  :selected?.format==='cmt'||(p.bandStorageMode??selected?.storage_mode)==='full_interval'?'全时样品':'样品谱图'
 return <aside className="legacy-view-rail spectrum-records" aria-label={title} tabIndex={0} onContextMenu={p.onContextMenu}><header><h2 title={`${p.visibleRecords.length} 条`}>{title}</h2><button aria-label="隐藏样品列表" onClick={p.onHide}>×</button></header>
   {!band&&selected?.kind!=='result'&&<div className="legacy-record-toolbar" role="toolbar" aria-label="样品列表操作">
   <SpectroscopyToolButton icon="sample-list-input" label="样品列表录入编号" disabled={!p.onEditSampleNumbers} onClick={p.onEditSampleNumbers}/>
   <SpectroscopyToolButton icon="sample-list-clear" label="清除样品编号" disabled={!p.onClearSampleNumbers} onClick={p.onClearSampleNumbers}/>
   {p.loadMulti && <SpectroscopyToolButton icon="multi-view" label="多样查看" onClick={p.loadMulti}/>}
   <SpectroscopyToolButton icon={p.recordLocked?'record-unlock':'record-lock'} label={p.recordLocked?'解锁谱带记录':'锁定谱带记录'} aria-pressed={p.recordLocked} disabled={!selected || (!p.recordLocked && !p.canLockRecords)} onClick={p.toggleLock}/>
  </div>}
  <div className="legacy-view-table-wrap spectrum-record-list" data-record-kind={band ? 'band' : 'sample'}><table className="legacy-view-table"><colgroup><col className="record-indicator"/>
   {band?<col className="record-name"/>:<><col className="record-number"/><col className="record-name"/><col className="record-concentration"/></>}</colgroup>
   <thead><tr><th className="row-indicator"/>{band?<th>谱带名称</th>:<><th>记录号</th><th>样品编号</th><th className="spectrum-concentration-toggle" aria-label="元素浓度"/></>}</tr></thead>
   <tbody onClick={event => {
     const row = (event.target as Element).closest<HTMLTableRowElement>('tr.spectrum-record-row')
     if (row) p.selectRecord(p.visibleRecords[Number(row.dataset.index)], !band && (event.ctrlKey || event.metaKey), !band && event.shiftKey)
   }}>{p.visibleRecords.map((record, index) => {
    if (record.id !== p.selectedId && record.id !== expandedId && !listed.has(record.id)) return rows[index]
    const recordNumber = record.band_id ?? record.record_index
    const panelId = `spectrum-concentrations-${record.id}`
    const expanded = !band && hasConcentrationPreview(record) && expandedId === record.id
    return <Fragment key={record.id}><RecordRow record={record} index={index} listed={listed.has(record.id)}
      band={band} selected={p.selectedId===record.id} locked={p.recordLocked} expanded={expanded} toggle={setExpandedId}/>
   {expanded && <tr><td colSpan={4} className="spectrum-concentration-cell">
     <div id={panelId} className="spectrum-concentration-panel" role="region" aria-label={`记录 ${recordNumber} 的估算浓度`}>
       <RecordConcentrations key={`${p.listRevision}:${record.kind === 'raw' ? p.currentMethodVersionId ?? 'no-method' : record.id}`} token={p.token} recordId={record.id}/>
     </div>
   </td></tr>}</Fragment>
   })}</tbody></table></div>
  <div className="legacy-view-footer">{formatSpectrumTime(selected?.measure_time, selected?.kind) || '测量时间未记录'}</div>
 </aside>
}
