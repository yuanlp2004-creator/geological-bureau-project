import type { AnalysisCurveLine, AnalysisCurvePoint, AnalysisCurveSnapshot, AnalysisQcGroup, AnalysisRun, AnalysisValueRange } from '../../api/analysis'
import { formatAnalysisValue } from '../../components/analysisUnits.ts'

type CurveDiagnostics = AnalysisCurveSnapshot['diagnostics']

export function curveQcIsCurrent(snapshot: AnalysisCurveSnapshot | undefined, qcId: number | undefined) {
  return Boolean(snapshot && (snapshot.qc_current ?? (snapshot.qc_snapshot_id === qcId)))
}

export function qcHasInvalidInternalStandard(group: AnalysisQcGroup) {
  return group.warnings.some(warning => warning.code === 'analysis_qc_internal_standard_invalid')
}

export function blockingMeasurementWarning(group: AnalysisQcGroup) {
  return group.warnings.find(warning => warning.code === 'analysis_qc_internal_standard_invalid'
    || warning.code === 'analysis_qc_peak_review'
    || warning.code === 'analysis_qc_peak_missing' || warning.code === 'analysis_capture_saturated')
}

export function qcHasInvalidMeasurement(group: AnalysisQcGroup) {
  return Boolean(blockingMeasurementWarning(group))
}

export function qcGroupBlocksPublishing(group: AnalysisQcGroup) {
  return group.statistics.effective_count === 0 || qcHasInvalidMeasurement(group)
    || (group.warnings.length > 0 && !group.warning_accepted)
}

export function qcGroupReviewed(group: AnalysisQcGroup) {
  return group.warning_accepted || group.members.some(member => !member.included || member.last_decision_id != null)
}

export function currentCurveFit(line: AnalysisCurveLine, qcId: number | undefined) {
  const fit = line.snapshots[line.snapshots.length - 1]
  const { workspace } = line
  return fit && curveQcIsCurrent(fit, qcId) && fit.adjustment_set_id === workspace.adjustment_set_id
    && fit.fit_mode === workspace.fit_mode && fit.coordinate_type === workspace.coordinate_type ? fit : undefined
}

export function nextReviewLine(run: AnalysisRun, index: number) {
  const lines = run.curves.lines
  return lines[index + 1] ?? lines.find(line => {
    const fit = currentCurveFit(line, run.quality.latest_snapshot?.id)
    return !fit || fit.id !== line.active_curve_snapshot_id
  })
}

export function hasCurrentMergedResults(run: AnalysisRun) {
  const ids = run.curves.merges[run.curves.merges.length - 1]?.curve_snapshot_ids
  return Boolean(ids?.length && ids.length === run.curves.lines.length && run.quality.latest_snapshot?.publishable
    && run.curves.lines.every(line =>
    line.active_curve_snapshot_id != null && ids.includes(line.active_curve_snapshot_id)
    && currentCurveFit(line, run.quality.latest_snapshot?.id)?.id === line.active_curve_snapshot_id))
}

const finiteNumber = (value: number | null | undefined): value is number =>
  value != null && Number.isFinite(value)

export const formatCurveNumber = (value: number | null | undefined, digits: number) =>
  finiteNumber(value) ? value.toFixed(digits) : '—'

export function sampleValueText(value: number | null, digits: number, range: AnalysisValueRange, unit?: string) {
  if (!finiteNumber(value)) return range.range_label || '—'
  const number = formatAnalysisValue(value, digits)
  const text = unit ? `${number} ${unit}` : number
  if (!range.range_label) return text
  return `${range.range_label}（${range.range_limited ? '兼容值' : '估计值'} ${text}）`
}

export function computeCurveKpis({ points, currentFit, shownSnapshot, previousSnapshot }: {
  points: readonly AnalysisCurvePoint[]
  currentFit: boolean
  shownSnapshot?: AnalysisCurveSnapshot
  previousSnapshot?: AnalysisCurveSnapshot
}) {
  const diagnostics = currentFit ? shownSnapshot?.diagnostics : undefined
  const correlation = diagnostics?.correlation ?? null
  const previousCorrelation = previousSnapshot?.diagnostics?.correlation
  const comparable = currentFit && shownSnapshot && previousSnapshot
    && shownSnapshot.line_id === previousSnapshot.line_id
    && shownSnapshot.coordinate_type === previousSnapshot.coordinate_type
    && (shownSnapshot.id !== previousSnapshot.id || shownSnapshot.result_sha256 !== previousSnapshot.result_sha256)

  return {
    correlation,
    deltaR: comparable && finiteNumber(correlation) && finiteNumber(previousCorrelation)
      ? correlation - previousCorrelation
      : null,
    activeCount: points.filter((item) => item.active && item.adjusted_intensity != null).length,
    pendingFit: !currentFit,
  }
}

export function findPreviousCurveSnapshot(snapshots: readonly AnalysisCurveSnapshot[], shown?: AnalysisCurveSnapshot) {
  if (!shown) return undefined
  const shownIndex = snapshots.findIndex((snapshot) => snapshot.id === shown.id)
  for (let index = shownIndex - 1; index >= 0; index--) {
    const snapshot = snapshots[index]
    if (snapshot.line_id === shown.line_id && snapshot.coordinate_type === shown.coordinate_type) return snapshot
  }
  return undefined
}

export function canToggleCurvePoint(
  point: AnalysisCurvePoint | undefined,
  canEdit: boolean,
  profile: AnalysisRun['calculation_profile'],
  activeCount: number,
) {
  return canEdit && point?.adjusted_intensity != null
    && !(profile === 'legacy_2_0_2' && point.active && activeCount <= 4)
}

export function relativeErrorTier(value: number | null | undefined): 'none' | 'ok' | 'warn' | 'high' {
  if (!finiteNumber(value)) return 'none'
  const magnitude = Math.abs(value)
  if (magnitude <= 5) return 'ok'
  return magnitude <= 15 ? 'warn' : 'high'
}

export function buildResidualSeries(points: readonly AnalysisCurvePoint[], diagnostics?: CurveDiagnostics | null) {
  const rows = diagnostics?.points ?? []
  const mode = rows.some((row) => finiteNumber(row.relative_error_percent)) ? 'relative' : 'absolute'
  const byIndex = new Map(rows.map((row) => [row.point_index, row]))
  const series = points.map((point) => {
    const row = byIndex.get(point.point_index)
    const candidate = mode === 'relative' ? row?.relative_error_percent : row?.residual
    const value = finiteNumber(candidate) ? candidate : null
    let missingReason: 'zero-standard' | 'unavailable' | null = null
    if (value === null) {
      missingReason = mode === 'relative' && row?.standard_value === 0 ? 'zero-standard' : 'unavailable'
    }
    return { pointIndex: point.point_index, name: point.name, value, active: point.active, missingReason }
  })
  return { mode, series }
}
