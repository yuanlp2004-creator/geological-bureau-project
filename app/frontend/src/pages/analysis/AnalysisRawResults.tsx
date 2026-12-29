import { type AnalysisRun } from '../../api'
import { analysisSampleLabel } from './analysisSampleNames'

// 父页面统一持有草稿、选中项和请求状态。
type PanelProps = {
  selected: AnalysisRun
}

export function AnalysisRawResults({
  selected,
}: PanelProps) {
  if (!selected.line_results.some(item => item.line_type === 'analysis')) return null
  const reviews = new Map(selected.interventions.map(review => [review.id, review]))
  return (
    <div className="analysis-matrix">
      <div className="surface-heading">
        <div>
          <h3>原始单/多样品结果矩阵</h3>
        </div>
        <span>{selected.line_results.filter((item) => item.line_type === 'analysis').length} 条结果</span>
      </div>
      <table>
        <thead>
          <tr>
            <th>样品</th>
            <th>谱线</th>
            <th>峰位</th>
            <th>峰高</th>
            <th>背景</th>
            <th>Sigma</th>
            <th>面积</th>
            <th>定量信号</th>
          </tr>
        </thead>
        <tbody>
          {selected.line_results
            .filter((item) => item.line_type === 'analysis')
            .map((item) => {
              const review = item.intervention_id ? reviews.get(item.intervention_id) : undefined
              const search = item.intermediates?.search as { found?: boolean } | undefined
              const fallback = item.intermediates?.peak_fallback
              const invalid = item.intermediates?.saturated ? '信号饱和'
                : item.intermediates?.invalid_internal_standard ? '无效内标'
                : search?.found === false ? '未找到有效峰' : null
              return (
                <tr key={item.id}>
                  <td>{analysisSampleLabel(selected, item.sample_position)}</td>
                  <td>
                    {item.element} {item.wavelength_nm.toFixed(3)}
                  </td>
                  <td>
                    {item.peak_position + 1}
                    {review?.action === 'accept' && <span title={review.reason}> · 人工复核（原 {review.before_position + 1}）</span>}
                    {review?.action === 'discard' && ' · 采用自动峰位'}
                  </td>
                  <td>{item.peak_height.toFixed(3)}</td>
                  <td>{item.background.toFixed(3)}</td>
                  <td>{item.gaussian_sigma?.toFixed(4) ?? '—'}</td>
                  <td>{item.gaussian_area?.toFixed(3) ?? '—'}</td>
                  <td>
                    {typeof fallback === 'string' && !item.intermediates?.saturated
                      ? <strong className="review-value" title={fallback}>{item.quantitative_signal.toFixed(5)}</strong>
                      : invalid ? <strong className="danger">{invalid} · 仅供复核</strong>
                      : <strong>{item.quantitative_signal.toFixed(5)}</strong>}
                  </td>
                </tr>
              )
            })}
        </tbody>
      </table>
    </div>
  )
}
