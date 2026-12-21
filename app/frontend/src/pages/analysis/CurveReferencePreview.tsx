import { useMemo, useState } from 'react'
import type { AnalysisCurveLine, AnalysisCurveSnapshot } from '../../api/analysis'
import { validateNumericText } from '../../components/numericInputModel'
import { SampleAnalysisValue } from './SampleAnalysisValue'
import { formatCurveNumber } from './standardCurveModel'

type ReferenceSample = NonNullable<AnalysisCurveLine['reference_samples']>[number]
type ReferenceValue = Pick<ReferenceSample, 'acquisition_task_id' | 'sample_group_position'> & {
  standard_value: number
}

type ReferenceAction =
  | { action: 'auto_correct'; base_snapshot_id: number; references: ReferenceValue[]; reason: string }
  | { action: 'restore_method'; reason: string }

export type CurveReferenceCalibration = {
  samples: readonly ReferenceSample[]
  canRestoreMethod: boolean
  apply: (payload: ReferenceAction, message: string) => Promise<boolean>
}

type Props = {
  calibration: CurveReferenceCalibration
  line: Pick<AnalysisCurveLine, 'unit'> & { decimal_places?: number }
  coordinate: AnalysisCurveSnapshot['coordinate_type']
  snapshotId?: number
  canEdit: boolean
  hidden: boolean
}

export function CurveReferencePreview({ calibration, line, coordinate, snapshotId, canEdit, hidden }: Props) {
  const [query, setQuery] = useState('')
  const [selectedOnly, setSelectedOnly] = useState(false)
  const [drafts, setDrafts] = useState<Record<string, string>>({})
  const [applying, setApplying] = useState(false)
  const rows = useMemo(() => {
    const counts = new Map<string, number>()
    for (const { sample_name } of calibration.samples) {
      const name = sample_name.trim().toLowerCase()
      counts.set(name, (counts.get(name) ?? 0) + 1)
    }
    return calibration.samples.map(sample => {
      const { sample_name: name, sample_group_position: position, acquisition_task_id: task } = sample
      const group = position == null ? `任务 ${task}` : `第 ${position + 1} 组`
      const label = (counts.get(name.trim().toLowerCase()) ?? 0) > 1 ? `${name} · ${group}` : name
      return { sample, key: `${task}/${position ?? ''}`, label }
    })
  }, [calibration.samples])
  const selectedCount = Object.keys(drafts).length
  const referenceValue = (input: string) => {
    const { value } = validateNumericText(input, { min: 0 })
    return coordinate === 'logarithmic' && value === 0 ? null : value
  }
  const references = rows.flatMap(({ sample, key }) => {
    const draft = drafts[key]
    const value = draft === undefined ? null : referenceValue(draft)
    return !sample.eligible || value == null ? [] : [{
      acquisition_task_id: sample.acquisition_task_id,
      sample_group_position: sample.sample_group_position,
      standard_value: value,
    }]
  })
  const filter = query.trim().toLowerCase()
  const visibleRows = hidden ? [] : rows.filter(({ key, label }) =>
    (!selectedOnly || key in drafts) && label.toLowerCase().includes(filter))
  const inputDisabled = !canEdit || applying

  const toggleReference = (key: string, remembered: number | null, checked: boolean) => {
    if (checked) setDrafts(previous => ({ ...previous, [key]: remembered == null ? '' : String(remembered) }))
    else {
      setDrafts(previous => {
        const next = { ...previous }
        delete next[key]
        return next
      })
      if (selectedCount === 1) setSelectedOnly(false)
    }
  }

  const apply = async () => {
    if (inputDisabled || snapshotId == null || !selectedCount || references.length !== selectedCount) return
    setApplying(true)
    try {
      if (await calibration.apply({
        action: 'auto_correct',
        base_snapshot_id: snapshotId,
        references,
        reason: '按本批标样一键校正',
      }, '校正完成，已更新分析值')) {
        setDrafts({})
        setSelectedOnly(false)
      }
    } finally {
      setApplying(false)
    }
  }

  return (
    <div className="curve-reference-preview" hidden={hidden} role="tabpanel" aria-label="数据预览">
      <div className="curve-reference-tools" role="group" aria-label="校正参考设置">
        <input type="search" aria-label="搜索样品号" placeholder="搜索样品号" value={query}
          onChange={event => setQuery(event.target.value)} />
        <button type="button" aria-pressed={selectedOnly} disabled={!selectedCount}
          onClick={() => { setSelectedOnly(!selectedOnly); setQuery('') }}>只看已选（{selectedCount}）</button>
        <button type="button" className="primary-button" onClick={() => void apply()}
          disabled={inputDisabled || snapshotId == null || !selectedCount || references.length !== selectedCount}>
          {applying ? '校正中…' : '一键校正'}
        </button>
      </div>
      <div className="standard-curve-table">
        <table className="curve-reference-table">
          <thead><tr>
            <th scope="col" title="勾选本批已测样品作为校正参考">样品号</th><th scope="col">分析值 ({line.unit})</th><th scope="col">强度值</th>
            <th scope="col">标准值 ({line.unit})</th>
          </tr></thead>
          <tbody>{visibleRows.map(({ sample, label, key }) => {
            const draft = drafts[key]
            const checked = draft !== undefined
            const invalid = checked && draft.trim() !== '' && referenceValue(draft) == null
            return <tr key={key} className={checked ? 'selected' : undefined}>
              <td><label className="curve-reference-name" title={sample.eligible ? label : `${label} · 无有效质控强度`}>
                <input type="checkbox" aria-label={`选择校正参考 ${label}`} checked={checked}
                  disabled={inputDisabled || (!sample.eligible && !checked)}
                  onChange={event => toggleReference(key, sample.reference_value, event.target.checked)} />
                <span>{label}</span>
              </label></td>
              <td>{snapshotId == null ? '—' : <SampleAnalysisValue result={sample} digits={line.decimal_places ?? 3} />}</td>
              <td>{formatCurveNumber(sample.intensity, 3)}</td>
              <td>{checked ? <input type="text" inputMode="decimal" aria-label={`标准值 ${label}`} value={draft}
                placeholder={coordinate === 'logarithmic' ? '> 0' : '≥ 0'}
                title={coordinate === 'logarithmic' ? '请输入大于 0 的标准值' : '请输入大于或等于 0 的标准值'}
                aria-invalid={invalid} disabled={inputDisabled || !sample.eligible}
                onChange={event => {
                  const value = event.target.value
                  setDrafts(previous => ({ ...previous, [key]: value }))
                }} /> : <span className="curve-reference-remembered">{sample.reference_value ?? '—'}</span>}</td>
            </tr>
          })}</tbody>
        </table>
        {!visibleRows.length && <p className="curve-reference-empty">{rows.length ? '未找到匹配的样品' : '暂无本批测量数据'}</p>}
      </div>
    </div>
  )
}
