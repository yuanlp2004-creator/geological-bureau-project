import { Fragment, useEffect, useState } from 'react'
import { ChevronDown } from 'lucide-react'
import type { SpectrumRecordSummary } from '../../api'
import { spectrumViewerApi, type SpectrumConcentrationPreview } from '../../api/spectrumViewer'
import { formatAnalysisValue } from '../../components/analysisUnits'
import { SpectroscopyToolButton } from '../../components/SpectroscopyToolButton'
import { RowSelectionArrow } from '../../components/RowSelectionArrow'

type Props = {
 token: string
 currentMethodVersionId?: number | null
 visibleRecords:SpectrumRecordSummary[]; selectedId:string|null; displayIds:string[]
 selectRecord:(record:SpectrumRecordSummary,additive?:boolean,range?:boolean)=>void; recordLocked:boolean
 evaporation:boolean; loadMulti?:()=>void; canLockRecords:boolean; toggleLock:()=>void; onHide:()=>void
 onEditSampleNumbers?:()=>void
 onClearSampleNumbers?:()=>void
 onContextMenu: React.MouseEventHandler<HTMLElement>
}

function RecordConcentrations({ token, recordId }: { token: string; recordId: string }) {
 const [rows, setRows] = useState<SpectrumConcentrationPreview['rows']>()
 useEffect(() => {
   const controller = new AbortController()
   setRows(undefined)
   spectrumViewerApi.spectrumConcentrations(token, recordId, controller.signal).then(result => {
     if (!controller.signal.aborted) setRows(result.rows)
   }).catch(() => {
     if (!controller.signal.aborted) setRows([])
   })
   return () => controller.abort()
 }, [token, recordId])

 if (!rows) return <span role="status" aria-label="正在计算浓度">…</span>
 if (!rows.length) return <span role="status" aria-label="暂无浓度">—</span>
 return <ul aria-label="元素浓度">{rows.map(row => <li key={row.line_id}>
   <span>{row.element}</span>
   <span className="spectrum-concentration-value">
     {row.concentration === null ? '—' : `${formatAnalysisValue(row.concentration, row.decimal_places)} ${row.unit}`}
   </span>
 </li>)}</ul>
}

const hasConcentrationPreview = (record: SpectrumRecordSummary) =>
  record.task_kind === 'sample' || record.format === 'cdt' || record.format === 'cmt'

export function SpectrumRecordList(p:Props) {
 const [expandedId, setExpandedId] = useState<string | null>(null)
 const selected=p.visibleRecords.find(item=>item.id===p.selectedId)
 const dispersion=selected?.format==='wdt'||selected?.format==='dispersion'
 const evaporation=p.evaporation||selected?.format==='edt'||selected?.task_kind==='evaporation'
 const band=dispersion||evaporation
 const title=dispersion?'色散文件':evaporation?'蒸发文件'
  :selected?.format==='cmt'||selected?.storage_mode==='full_interval'?'全时样品':'样品谱图'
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
   <tbody>{p.visibleRecords.map(record => {
    const recordNumber = record.band_id ?? record.record_index
    const panelId = `spectrum-concentrations-${record.id}`
    const expanded = !band && hasConcentrationPreview(record) && expandedId === record.id
    return <Fragment key={record.id}><tr aria-selected={p.displayIds.includes(record.id)} className="spectrum-record-row"
    title={band?undefined:'单击查看，Shift 连选，Ctrl 逐条叠加'} onClick={event=>p.selectRecord(record,!band&&(event.ctrlKey||event.metaKey),!band&&event.shiftKey)}>
    <td className="row-indicator">{p.selectedId===record.id&&<RowSelectionArrow />}</td>
    {!band&&<td>{recordNumber}</td>}
    <td><button disabled={p.recordLocked&&record.id!==p.selectedId} title={record.band_name||record.sample_name||record.id}
      aria-label={!band&&!record.sample_name ? `记录 ${recordNumber}` : undefined}
     >{band?record.band_name||record.sample_name||record.id:record.sample_name??''}</button></td>
    {!band&&<td className="spectrum-concentration-toggle">{hasConcentrationPreview(record) &&
      <button type="button" aria-label={`记录 ${recordNumber} 的元素浓度`} aria-expanded={expanded}
        aria-controls={expanded ? panelId : undefined} title="元素浓度" onClick={event => {
          event.stopPropagation()
          setExpandedId(expanded ? null : record.id)
        }}><ChevronDown size={16} aria-hidden="true"/></button>}</td>}
   </tr>{expanded && <tr><td colSpan={4} className="spectrum-concentration-cell">
     <div id={panelId} className="spectrum-concentration-panel" role="region" aria-label={`记录 ${recordNumber} 的估算浓度`}>
       <RecordConcentrations key={record.kind === 'raw' ? p.currentMethodVersionId ?? 'no-method' : record.id} token={p.token} recordId={record.id}/>
     </div>
   </td></tr>}</Fragment>
   })}</tbody></table></div>
  <div className="legacy-view-footer">{selected?.measure_time?.replace('T',' ').slice(0,19)||'测量时间未记录'}</div>
 </aside>
}
