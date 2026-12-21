import { memo, useCallback, useMemo, type RefObject } from 'react'
import { displayIntensity } from '../../components/spectrumCoordinates'
import { SampleNumber } from '../../components/SampleCompensation'
import { sampleNumberLabel } from '../../components/sampleNumberLabel'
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

const PointRow = memo(function PointRow({ record, selected, value }: {
  record: SpectrumRecordSummary; selected: boolean; value?: number
}) {
  return <tr data-id={record.id} aria-selected={selected}>
            <td>{record.band_id ?? record.record_index}</td>
            <td><SampleNumber notice={record.compensation_notice}>{sampleNumberLabel(record.sample_name, record)}</SampleNumber></td>
            <td>{record.sample_no === 0 ? '' : record.sample_no ?? (record.repeat_index == null ? '—' : record.repeat_index + 1)}</td>
            <td data-record-id={record.id} title={value?.toString()}>{value != null ? displayIntensity(value) : ''}</td>
          </tr>
})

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
  const staticRows = useMemo(() => visibleRecords.map(record =>
    <PointRow key={record.id} record={record} selected={false}/>), [visibleRecords])
  return (
    <div className="legacy-multi-point-table" role="region" aria-label="多样品同点强度" tabIndex={0}
      ref={attachMultiTable} onScroll={event => { multiTableScroll.current = event.currentTarget.scrollTop }}>
      <table className="legacy-view-table">
        <thead><tr><th>记录号</th><th>样品编号</th><th>样品序号</th><th>积分强度</th></tr></thead>
        <tbody onClick={event => {
          const id = (event.target as Element).closest<HTMLTableRowElement>('tr')?.dataset.id
          if (!id) return
          if (plottedCurves.has(id)) setPriorityId(id)
          else {
            const record = visibleRecords.find(item => item.id === id)
            if (record) selectRecord(record)
          }
        }}>{visibleRecords.map((record, index) => {
          const curve = plottedCurves.get(record.id)
          if (!curve) return overlay ? null : staticRows[index]
          const sameCcd = details[record.id]?.ccd?.index === active?.ccd?.index
          const datum = cursor && sameCcd ? curve?.data.find(item => item.point.point_index === cursor.datum.point.point_index) : null
          return <PointRow key={record.id} record={record} selected={record.id === priorityId} value={datum?.y}/>
        })}</tbody>
      </table>
    </div>
  )
}
