import { useState } from 'react'
import type { AnalysisRun } from '../../api'
import { ViewerDialog } from '../spectra/ViewerDialog'
import { SampleAnalysisValue } from './SampleAnalysisValue'
import { groupSampleLabel } from './analysisSampleNames'

// A historical merge is read-only, even if the batch has since been recalculated.
export function AnalysisSamples({ selected, onClose }: { selected: AnalysisRun; onClose: () => void }) {
  const merges = selected.curves.merges
  const [id, setId] = useState(merges[merges.length - 1]?.id)
  const merged = merges.find(item => item.id === id)
  if (!merged) return null
  const label = groupSampleLabel(selected)
  return (
    <ViewerDialog width={680} title="合并记录" onClose={onClose}>
      <div className="analysis-merge-history dialog-scroll-body">
        <label>合并版本
          <select value={id} onChange={event => setId(Number(event.target.value))}>
            {merges.map(item => <option key={item.id} value={item.id}>
              #{item.sequence} · {item.results.length} 个样品
            </option>)}
          </select>
        </label>
        <span>{selected.method_name} v{selected.method_version} · 曲线 {merged.curve_snapshot_ids.map(cid => `#${cid}`).join('、')}</span>
        <div key={merged.id} className="analysis-matrix dialog-scroll-region" role="region" aria-label="合并记录明细" tabIndex={0}>
          {merged.results.length ? <table aria-label="样品合并结果">
            <thead><tr><th>样品</th><th>元素</th><th>采用谱线 (nm)</th><th>强度</th><th>分析值</th></tr></thead>
            <tbody>{merged.results.flatMap(sample => sample.values.map(value => {
              const line = selected.curves.lines.find(item => item.line_id === value.line_id)
              return <tr key={`${sample.acquisition_task_id}/${sample.sample_group_position ?? ''}/${value.line_id}`}>
                <td>{label(sample)}</td><td>{value.element}</td><td>{line?.wavelength_nm.toFixed(4)}</td>
                <td>{value.intensity.toFixed(6)}</td>
                <td><SampleAnalysisValue result={value} digits={line?.decimal_places ?? 3} unit={line?.unit} /></td>
              </tr>
            }))}</tbody>
          </table> : <p>本次合并没有试样结果。</p>}
        </div>
      </div>
    </ViewerDialog>
  )
}
