import type { AnalysisRun, Report } from '../../api'
import { formatSpectrumTime } from '../../components/dateFormat.ts'

// FmViewSingle records the end of measurement. GetDefaultDatName uses that
// time to the minute, without the file extension in the report number field.
export function analysisReportNumber(run: AnalysisRun) {
  const time = formatSpectrumTime(run.completed_at ?? run.updated_at).replace(/\D/g, '')
  const suffix = time.length >= 12 ? `_${time.slice(0, 8)}_${time.slice(8, 12)}` : `_${run.id}`
  const name = run.method_name.slice(0, 40 - suffix.length).replace(/[\uD800-\uDBFF]$/, '')
  return name + suffix
}

export function matchesAnalysisReport(report: Report, run: AnalysisRun) {
  const merge = run.curves.merges[run.curves.merges.length - 1]
  const source = report.model.runs[0]
  return Boolean(merge && report.source_run_ids.length === 1 && report.source_run_ids[0] === run.id
    && source?.id === run.id && source.method_version_id === run.method_version_id
    && source.merge_snapshot_id === merge.id && source.qc_snapshot_id === run.quality.latest_snapshot?.id
    && report.template_key === 'analysis-standard' && report.arrangement === 'standard'
    && 'table_layout' in report.model && report.model.table_layout === 'legacy_matrix'
    && Object.values(report.filter).every(value => !value))
}
