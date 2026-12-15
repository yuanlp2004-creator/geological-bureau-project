import { useCallback, type RefObject } from 'react'
import type { SpectrumPlotCurve, SpectrumPlotCursor } from '../../components/SpectrumPlot'
import type { SpectrumRecord, SpectrumRecordSummary } from '../../api'

type Props = {
  visibleRecords: SpectrumRecordSummary[]
  details: Record<string, SpectrumRecord>
  active: SpectrumRecord | null
  overlay: boolean
  curves: SpectrumPlotCurve[]
  cursor: SpectrumPlotCursor | null
  priorityId: string | null
  setPriorityId: (id: string) => void
  selectRecord: (record: SpectrumRecordSummary) => void
  multiTableScroll: RefObject<number>
}

export function SpectrumMultiTable({ visibleRecords, details, active, overlay, curves, cursor,
  priorityId, setPriorityId, selectRecord, multiTableScroll }: Props) {
  const attachMultiTable = useCallback((node: HTMLDivElement | null) => {
    if (!node) return
    node.scrollTop = multiTableScroll.current
    const step = (direction: number) => {
      const rowHeight = node.querySelector<HTMLTableRowElement>('tbody tr')?.offsetHeight
      if (rowHeight) node.scrollTop = (Math.round(node.scrollTop / rowHeight) + direction) * rowHeight
    }
    const wheel = (event: WheelEvent) => {
      if (event.ctrlKey || !event.deltaY) return
      event.preventDefault()
      step(Math.sign(event.deltaY))
    }
    const keydown = (event: KeyboardEvent) => {
      if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return
      event.preventDefault()
      step(event.key === 'ArrowUp' ? -1 : 1)
    }
    node.addEventListener('wheel', wheel, { passive: false })
    node.addEventListener('keydown', keydown)
    return () => {
      node.removeEventListener('wheel', wheel)
      node.removeEventListener('keydown', keydown)
    }
  }, [])
  const plottedCurves = new Map(curves.map(curve => [curve.id, curve]))
  return (
    <div className="legacy-multi-point-table" role="region" aria-label="多样品同点强度" tabIndex={0}
      ref={attachMultiTable} onScroll={event => { multiTableScroll.current = event.currentTarget.scrollTop }}>
      <table className="legacy-view-table">
        <thead><tr><th>记录号</th><th>样品编号</th><th>样品序号</th><th>积分强度</th></tr></thead>
        <tbody>{(overlay ? visibleRecords.filter(record => plottedCurves.has(record.id)) : visibleRecords).map(record => {
          const curve = plottedCurves.get(record.id)
          const sameCcd = details[record.id]?.ccd?.index === active?.ccd?.index
          const datum = cursor && sameCcd ? curve?.data.find(item => item.point.point_index === cursor.datum.point.point_index) : null
          const choose = () => curve ? setPriorityId(record.id) : selectRecord(record)
          return <tr key={record.id} aria-selected={record.id === priorityId} onClick={choose}>
            <td>{record.band_id ?? record.record_index}</td>
            <td>{record.sample_name ?? ''}</td>
            <td>{record.sample_no === 0 ? '' : record.sample_no ?? (record.repeat_index == null ? '—' : record.repeat_index + 1)}</td>
            <td data-record-id={record.id}>{datum?.y.toFixed(6) ?? ''}</td>
          </tr>
        })}</tbody>
      </table>
    </div>
  )
}
