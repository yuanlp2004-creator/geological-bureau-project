import type { SpectrumConcentrationPreview } from '../api/spectrumViewer'
import { formatAnalysisValue } from './analysisUnits'
import { displayLines } from './spectrumLineOrder'

type ConcentrationRow = SpectrumConcentrationPreview['rows'][number]
export const previewErrors: Record<string, string> = {
  analysis_frame_peak_missing: '未检出峰',
  analysis_frame_internal_peak_missing: '内标峰无效',
  analysis_capture_saturated: '信号饱和',
  analysis_internal_standard_missing: '内标无效',
  analysis_curve_points_insufficient: '标准点不足',
  analysis_line_outside_ccd: '超出 CCD 范围',
  analysis_gaussian_fit_failed: '拟合失败',
  analysis_band_missing: '缺少强度',
  spectrum_concentration_frames_missing: '缺少曝光帧',
  spectrum_concentration_method_required: '请先打开方法',
  spectrum_concentration_layout_incompatible: '方法不匹配',
}

function concentrationDisplay(row: ConcentrationRow) {
  const failure = previewErrors[row.code ?? ''] ?? (row.peak_found === false && !row.peak_fallback ? '未检出峰' : null)
  if (failure || row.concentration == null || !Number.isFinite(row.concentration)) {
    return { status: failure ?? row.message ?? '无法估算', invalid: true }
  }
  const value = `${formatAnalysisValue(row.concentration, row.decimal_places)} ${row.unit}`
  const signalStatus = row.range_status === 'above' ? '信号高于上限'
    : row.range_status === 'below' ? '信号低于下限'
    : row.code === 'analysis_curve_out_of_range' || row.range_limited ? '超出曲线范围' : null
  const contentStatus = row.content_status === 'above' ? '含量高于上限'
    : row.content_status === 'below' ? '含量低于下限'
    : row.code === 'analysis_content_out_of_range' ? '含量超范围' : null
  if (!signalStatus && !contentStatus) return { value }

  const limit = !row.range_limited ? '' : row.range_status === 'above' ? '封顶'
    : row.range_status === 'below' ? '限低' : '限值'
  const details = [
    row.quantitative_signal != null && `定量信号 ${row.quantitative_signal}`,
    row.range_min != null && row.range_max != null && `标准曲线信号范围 ${row.range_min} – ${row.range_max}`,
    limit ? `按旧版规则${limit}的兼容值 ${value}，仅供参考` : '超出标定范围，仅供参考',
    signalStatus && contentStatus,
  ].filter(Boolean).join('\n')
  if (limit) return { value: row.peak_fallback ? value : undefined, status: `${signalStatus}（${limit}）`, details }
  return { value, status: `${signalStatus ?? contentStatus}（估计值）`, details }
}

export function ConcentrationValues({ preview, byWavelength = false }: { preview: SpectrumConcentrationPreview; byWavelength?: boolean }) {
 const { rows, method_name, method_version, method_notice } = preview
 if (!rows.length) return <span role="status" title={method_notice || '当前方法没有可供估算的分析谱线'}>暂无分析谱线</span>
 const counts = new Map<string, number>()
 for (const { element } of rows) counts.set(element, (counts.get(element) ?? 0) + 1)
 return <ul aria-label="元素浓度">{(byWavelength ? displayLines(rows) : rows).map(row => {
   const { status, invalid, value, details } = concentrationDisplay(row)
   const warning = value && (row.peak_fallback || status)
   const line = `${row.element} ${row.wavelength_nm} nm`
   const center = row.expected_point_index == null ? null : `寻峰中心 ${row.expected_point_index + 1}`
   const peak = row.point_index == null ? null : `${row.peak_found ? '峰位' : '取值点'} ${row.point_index + 1}`
   const title = [line, value, status, center, peak, row.message || row.peak_fallback, details, `${method_name}（版本 ${method_version}）`, method_notice].filter(Boolean).join('\n')
   return <li key={row.line_id} title={title} aria-label={title}>
     <span>{row.element}{(counts.get(row.element) ?? 0) > 1 && ` ${Number(row.wavelength_nm.toFixed(4))} nm`}</span>
     <span className="spectrum-concentration-value">
       {value ? warning ? <span className="review-value">{value}</span> : value
         : <span className={invalid ? 'spectrum-concentration-error' : 'spectrum-concentration-warning'}>{status}</span>}
     </span>
   </li>
 })}</ul>
}
