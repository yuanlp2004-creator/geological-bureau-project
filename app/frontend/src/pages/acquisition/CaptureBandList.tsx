import { Fragment, useContext, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import type { useSampleManagement } from '../../components/useSampleManagement'
import { LegacyDeskDock } from './legacyDesk'
import { RowSelectionArrow } from '../../components/RowSelectionArrow'
import { SampleNumber } from '../../components/SampleCompensation'

type RecordRow = { id: number; name: string; detail?: string; notice?: string; concentrations?: ReactNode }
export function CaptureBandList({ title, rows, selected, disabled, onChoose, actions, management, variant = 'sample', emptyText, showReturn = true }:
  { title: string; rows: RecordRow[]; selected: number | null; disabled: boolean;
    management?: ReturnType<typeof useSampleManagement>
    onChoose: (id: number | null) => void; actions?: ReactNode; variant?: 'sample' | 'band'; emptyText?: string; showReturn?: boolean }) {
  const dock = useContext(LegacyDeskDock)
  const list = useRef<HTMLDivElement>(null)
  const panelId = useId()
  const [expandedId, setExpandedId] = useState<number | null>(null)
  const expanded = expandedId !== null && rows.some(row => row.id === expandedId && row.concentrations)
  useLayoutEffect(() => {
    if (!expanded) { setExpandedId(null); return }
    const panel = list.current
    const detail = panel?.querySelector('tr.capture-concentration-detail')
    if (!panel || !detail) return
    // Keep the record and its values together when the last row expands.
    const reveal = () => {
      const viewport = panel.getBoundingClientRect()
      const top = detail.previousElementSibling!.getBoundingClientRect().top
      const bottom = detail.getBoundingClientRect().bottom
      if (bottom > viewport.bottom) panel.scrollTop += Math.min(bottom - viewport.bottom, top - viewport.top)
    }
    const observer = new ResizeObserver(reveal)
    observer.observe(detail)
    return () => observer.disconnect()
  }, [expanded, expandedId])
  useLayoutEffect(() => {
    const panel = list.current
    const row = panel?.querySelector('tr[aria-selected=true]')
    if (!panel || !row) return
    // Scroll only this dock. Bringing the whole workbench into view would move the
    // controls under the operator's pointer after an automatic sample advance.
    const box = panel.getBoundingClientRect()
    const item = row.getBoundingClientRect()
    if (item.bottom > box.bottom) panel.scrollTop += item.bottom - box.bottom
    else if (item.top < box.top) panel.scrollTop -= box.top - item.top
  }, [selected, rows.length])
  return <aside className="spectroscopy-records" data-record-kind={variant} aria-label={title}>
    <header className="legacy-dock-caption"><h2>{title}</h2>{management?.button}{dock.closeRecords && <button type="button" className="legacy-dock-close" aria-label="隐藏样品面板" onClick={dock.closeRecords}>×</button>}</header>
    {actions && <div className="capture-record-actions" role="group" aria-label="已摄样品记录操作">{actions}</div>}
    <div ref={list} className="capture-record-table"><table>
      <colgroup><col className="record-indicator"/>{variant === 'sample' && <col className="record-number"/>}
        <col className="record-name"/>{variant === 'sample' && <col className="record-concentration"/>}</colgroup>
      <thead><tr><th aria-label="当前记录"/>{variant === 'sample' ? <><th>记录号</th><th>样品编号</th><th>含量</th></> : <th>谱带名称</th>}</tr></thead>
      <tbody>{rows.map((row, index) => {
        const open = expanded && expandedId === row.id
        return <Fragment key={row.id}>
          <tr {...management?.rowProps(row.id)} aria-selected={selected === row.id}
            onClick={event => { if (!disabled && !(event.target as Element).closest('button')) onChoose(row.id) }}>
            <td className="record-indicator">{selected === row.id && <RowSelectionArrow />}</td>
            {variant === 'sample' && <td>{index + 1}</td>}
            <td><button type="button" title={row.detail ? `${row.name} · ${row.detail}` : row.name}
              aria-pressed={selected === row.id} disabled={disabled} onClick={() => onChoose(row.id)}>
              <SampleNumber notice={row.notice}><strong>{row.name}</strong></SampleNumber>
              {variant === 'band' && row.detail && <small>{row.detail}</small>}</button></td>
            {variant === 'sample' && <td className="spectrum-concentration-toggle">
              {row.concentrations && <button type="button" aria-expanded={open} aria-controls={open ? panelId : undefined}
                aria-label={`记录 ${index + 1} 的样品含量`} title={open ? '收起样品含量' : '展开样品含量'}
                onPointerDown={event => event.stopPropagation()}
                onClick={event => { event.stopPropagation(); setExpandedId(open ? null : row.id) }} />}
            </td>}
          </tr>
          {open && <tr className="capture-concentration-detail"><td id={panelId} colSpan={4}>{row.concentrations}</td></tr>}
        </Fragment>
      })}{!rows.length && <tr className="legacy-empty-record"><td className="record-indicator"/>{emptyText
        ? <td className="capture-empty-message" colSpan={variant === 'sample' ? 3 : 1}>{emptyText}</td>
        : <><td/>{variant === 'sample' && <><td/><td/></>}</>}</tr>}</tbody></table></div>
    {showReturn && selected !== null && rows.some(row => row.id === selected) && <button type="button" className="capture-record-return"
      disabled={disabled} onClick={() => onChoose(null)}>返回当前谱图</button>}
    <div className="legacy-record-footer" />
  </aside>
}
