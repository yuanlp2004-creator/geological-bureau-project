import { ChevronDown, Trash2 } from 'lucide-react'
import { useRef, useState } from 'react'
import type { StandardPoint } from '../../api'
import { NumericInput } from '../../components/NumericInput'
import { unitScale } from '../../components/analysisUnits'

const ROW_COUNT = 5
const COLUMN_COUNT = 10
const SLOT_COUNT = ROW_COUNT * COLUMN_COUNT
const MIN_POINTS = 4

export function placePoints(points: StandardPoint[], imported: boolean) {
  const slots = new Array<number | undefined>(SLOT_COUNT).fill(undefined)
  const unmatched: number[] = []
  points.forEach(({ name }, index) => {
    const match = /^S(0|[1-9]\d?)$/i.exec(name.trim())
    // 旧方法迁移把零起点的标准号加一后保存，采集和分析依赖已保存的名称。
    const slot = match ? Number(match[1]) - Number(imported) : -1
    if (slot >= 0 && slot < SLOT_COUNT && slots[slot] === undefined) slots[slot] = index
    else unmatched.push(index)
  })
  return slots.map((index) => index ?? unmatched.shift())
}

export function StandardPointsGrid({ points, unit, imported, canWrite, busy, invalidFields, errorId, onChange }: {
  points: StandardPoint[]
  unit: string
  imported: boolean
  canWrite: boolean
  busy: boolean
  invalidFields: readonly string[]
  errorId?: string
  onChange: (points: StandardPoint[]) => void
}) {
  const [showDetails, setShowDetails] = useState(false)
  const table = useRef<HTMLTableElement>(null)
  const slots = placePoints(points, imported)
  const [selection, setSelection] = useState(() => Math.max(0, slots.findIndex((index) => index !== undefined)))
  const selectedIndex = slots[selection]
  const selected = selectedIndex === undefined ? undefined : points[selectedIndex]
  const editable = canWrite && !busy
  const canDelete = editable && points.length > MIN_POINTS
  const replace = (index: number, change: Partial<StandardPoint>) =>
    points.map((point, position) => position === index ? { ...point, ...change } : point)
  const remove = (index: number) => {
    if (canDelete) onChange(points.filter((_, position) => position !== index))
  }

  const invalidCount = invalidFields.includes('standard_points')
  return <section aria-label="标准点" data-line-field="standard_points"
    aria-invalid={invalidCount || undefined} aria-describedby={invalidCount ? errorId : undefined}>
    <div className="spectral-section-title standard-points-title">
      <button type="button" className="spectral-section-toggle" aria-label="标准点详情"
        title="标准点名称、启用状态和删除" aria-expanded={showDetails} onClick={() => setShowDetails(open => !open)}>
        标准点<ChevronDown size={13} />
      </button>
      {showDetails && <span>{points.length}/{SLOT_COUNT} · 含量 / 浓度 ({unit})</span>}
    </div>
    <div className="standard-points-wrap">
      <table className="standard-points-table" ref={table} aria-label={`标准点含量 / 浓度 (${unit})`}>
        <colgroup><col className="standard-points-heading" /><col span={COLUMN_COUNT} /></colgroup>
        <thead><tr><th scope="col">S</th>{Array.from({ length: COLUMN_COUNT }, (_, column) =>
          <th scope="col" key={column} data-current-axis={selection % COLUMN_COUNT === column || undefined}>{column}</th>)}</tr></thead>
        <tbody>{Array.from({ length: ROW_COUNT }, (_, row) => <tr key={row}>
          <th scope="row" aria-label={String(row * COLUMN_COUNT)}
            data-current-axis={Math.floor(selection / COLUMN_COUNT) === row || undefined}>{row ? row * COLUMN_COUNT : ''}</th>
          {Array.from({ length: COLUMN_COUNT }, (_, column) => {
            const slot = row * COLUMN_COUNT + column
            const index = slots[slot]
            const point = index === undefined ? undefined : points[index]
            const slotName = `S${slot}`
            const savedName = `S${slot + Number(imported)}`
            const field = `standard_points.${slot}`
            const invalid = invalidFields.includes(field)
            const updateValue = (value: number | null) => {
              if (!editable) return
              if (index !== undefined) {
                if (value === null) remove(index)
                else if (value !== point?.value) onChange(replace(index, { value }))
              } else if (value !== null && points.length < SLOT_COUNT) {
                onChange([...points, { name: savedName, value, active: true }])
              }
            }
            const requiredPoint = !canDelete ? point : undefined
            return <td key={slot} data-standard-selected={selection === slot || undefined}
              data-standard-inactive={point?.active === false || undefined}>
              <NumericInput className="standard-point-value"
                {...(requiredPoint ? { value: requiredPoint.value, onValueChange: updateValue } :
                  { required: false, value: point?.value, onValueChange: updateValue })}
                data-standard-slot={slot} aria-label={`${slotName} 含量 / 浓度`}
                data-line-field={field} aria-invalid={invalid || undefined} aria-describedby={invalid ? errorId : undefined}
                title={point ? `${point.name || slotName} · ${point.value}${point.active ? '' : '（停用）'}` : slotName}
                min={9.9e-7 / unitScale(unit)} max={9999999} step="any" commitOnChange={false}
                readOnly={!canWrite} disabled={busy}
                onFocus={(event) => {
                  setSelection(slot)
                  if (editable) event.currentTarget.select()
                }}
                onKeyDown={(event) => {
                  if (event.key !== 'Enter' || !editable || event.nativeEvent.isComposing || !event.currentTarget.validity.valid) return
                  const next = (slot + (event.shiftKey ? SLOT_COUNT - 1 : 1)) % SLOT_COUNT
                  event.preventDefault()
                  table.current?.querySelector<HTMLInputElement>(`[data-standard-slot="${next}"]`)?.focus()
                }} />
              <span className="standard-point-display" aria-hidden="true">
                {point && Number(point.value.toPrecision(7))}
              </span>
            </td>
          })}
        </tr>)}</tbody>
      </table>
    </div>
    {showDetails && <div className="standard-points-detail">
      <strong>S{selection}</strong>
      {selected && selectedIndex !== undefined && <>
        <label>名称 <input key={`${selectedIndex}:${selected.name}`} defaultValue={selected.name} maxLength={50}
          disabled={busy} readOnly={!canWrite}
          onBlur={(event) => {
            const name = event.currentTarget.value
            if (!editable || name === selected.name) return
            const next = replace(selectedIndex, { name })
            setSelection(placePoints(next, imported).indexOf(selectedIndex))
            onChange(next)
          }}
          onKeyDown={(event) => {
            if (event.nativeEvent.isComposing) return
            if (event.key === 'Escape') event.currentTarget.value = selected.name
            if (event.key === 'Enter' || event.key === 'Escape') event.currentTarget.blur()
          }} /></label>
        <label><input type="checkbox" checked={selected.active} disabled={!editable}
          onChange={(event) => onChange(replace(selectedIndex, { active: event.currentTarget.checked }))} /> 启用</label>
        {canWrite && <button type="button" className="icon-button compact danger" aria-label="删除标准点"
          title={canDelete ? '删除标准点' : `至少保留 ${MIN_POINTS} 个标准点`}
          disabled={!canDelete} onClick={() => remove(selectedIndex)}><Trash2 size={14} /></button>}
      </>}
    </div>}
  </section>
}
