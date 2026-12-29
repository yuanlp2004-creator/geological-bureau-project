import type { AnalysisValueRange } from '../../api/analysis'
import { sampleValueText } from './standardCurveModel'

type Props = {
  result: AnalysisValueRange & ({ calculated_value: number | null } | { value: number })
  digits: number
  unit?: string
}

export function SampleAnalysisValue({ result, digits, unit }: Props) {
  const value = 'calculated_value' in result ? result.calculated_value : result.value
  const text = sampleValueText(value, digits, result, unit)
  if (!result.range_label && !result.peak_fallback) return text
  const { range_min, range_max } = result
  const bounds = range_min != null && range_max != null ? `标准信号范围 ${range_min} ～ ${range_max}。` : ''
  if (value != null && Number.isFinite(value)) {
    const review = result.peak_fallback ? `${result.peak_fallback}（已人工确认）` : ''
    const title = [text, bounds, review].filter(Boolean).join('\n')
    return <span className="review-value" title={title} aria-label={title}>{sampleValueText(value, digits, {}, unit)}</span>
  }
  return <span className="sample-range-warning" title={`${bounds}仅供复核，不作定量依据。`}>{text}</span>
}
