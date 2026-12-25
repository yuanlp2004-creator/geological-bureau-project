import { api, type AnalysisCurveSnapshot, type AnalysisRun } from '../../api'
import type { AnalysisCurveLine } from '../../api/analysis'
import { ContextMenu, useContextMenu } from '../../components/ContextMenu'
import { ChevronDown, Printer } from 'lucide-react'
import { StandardCurveWorkspace, standardCurveLineLabel, type StandardCurveAdjustment, type CurveCorrections } from './StandardCurveWorkspace'
import { currentCurveFit, findPreviousCurveSnapshot } from './standardCurveModel'

type PanelProps = {
  curveLine: AnalysisCurveLine
  canCurve: boolean
  curveAction: (lineId: string, payload: Record<string, unknown>, success: string, afterSuccess?: () => void) => void
  busy: boolean
  selected: AnalysisRun
  mutate: (operation: () => Promise<AnalysisRun>, success: string) => Promise<boolean>
  token: string
  shownSnapshot: AnalysisCurveSnapshot | undefined
  showPreview: (snapshot: AnalysisCurveSnapshot, mode: 'image' | 'text') => Promise<void>
  canPrint: boolean
  printCurve: (snapshot: AnalysisCurveSnapshot, mode: 'image' | 'text') => Promise<void>
  selectLine: (lineId: string) => void
  corrections: CurveCorrections
  repeatability?: { pending: number; check: () => void }
  next: { disabled: boolean; action: () => void }
}

export function AnalysisCurves({
  curveLine, canCurve, curveAction, busy, selected, mutate, token, shownSnapshot, showPreview, canPrint, printCurve, selectLine, corrections, repeatability, next,
}: PanelProps) {
  const { workspace, line_id: lineId } = curveLine
  const legacy = selected.calculation_profile === 'legacy_2_0_2'
  const currentFit = Boolean(currentCurveFit(curveLine, selected.quality.latest_snapshot?.id))
  const outputMenu = useContextMenu<null>()
  const canEdit = !busy && !repeatability?.pending && canCurve && selected.status === 'completed' && Boolean(selected.quality.latest_snapshot)
  const previousSnapshot = findPreviousCurveSnapshot(curveLine.snapshots, shownSnapshot)
  const samplePreview = shownSnapshot?.diagnostics?.sample_preview ?? selected.curves.results
    .filter((item) => !item.is_standard && item.curve_snapshot_id === shownSnapshot?.id)
  const canOutput = currentFit && !busy
  const invalidInternal = selected.quality.latest_snapshot?.groups
    .filter(group => group.line_id === lineId)
    .flatMap(group => group.warnings)
    .find(warning => warning.code === 'analysis_qc_internal_standard_invalid')

  const fit = () => void mutate(() => api.fitAnalysisCurve(token, selected.id, lineId, {
    reason: '复核标准点后重新拟合'
  }), '新的标准曲线拟合已生成')
  const adjust = (payload: StandardCurveAdjustment, message: string, refit = false) =>
    curveAction(lineId, payload, message, legacy && refit ? fit : undefined)

  return <StandardCurveWorkspace key={`${selected.id}/${lineId}`} line={curveLine} workspace={workspace}
    profile={selected.calculation_profile} shownSnapshot={shownSnapshot} previousSnapshot={previousSnapshot} currentFit={currentFit}
    canEdit={canEdit} fit={fit} adjust={adjust} samplePreview={currentFit ? samplePreview : []} corrections={corrections}
    fitBlock={invalidInternal?.message}
    referenceCalibration={{
      samples: curveLine.reference_samples ?? [],
      canRestoreMethod: Boolean(curveLine.can_restore_method),
      apply: (payload, message) => mutate(() => api.analysisCurveAction(token, selected.id, lineId, payload), message),
    }}
    toolbar={<>
      <button type="button" disabled={next.disabled} onClick={next.action}>下一谱线</button>
      <select aria-label="分析谱线" value={lineId} disabled={busy} onChange={(event) => selectLine(event.target.value)}>
        {selected.curves.lines.map((line) => <option key={line.line_id} value={line.line_id}>{standardCurveLineLabel(line)}</option>)}
      </select>
      {repeatability && <button type="button" disabled={busy} onClick={repeatability.check} title={invalidInternal?.message}>
        {repeatability.pending ? `数据检查（${repeatability.pending} 组待复核）` : '数据检查'}
      </button>}
      <button type="button" className="curve-output-button" disabled={!canOutput} aria-haspopup="menu" aria-expanded={Boolean(outputMenu.target)}
        onClick={event => outputMenu.open(event, null)}><Printer aria-hidden="true" size={15} />打印与预览<ChevronDown size={12} /></button>
      {outputMenu.target && shownSnapshot && <ContextMenu target={outputMenu.target} close={outputMenu.close} label="打印与预览" groups={[
        [{ label: '打印标准', disabled: !canPrint, run: () => void printCurve(shownSnapshot, 'text') },
          { label: '打印曲线', disabled: !canPrint, run: () => void printCurve(shownSnapshot, 'image') }],
        [{ label: '文本预览', run: () => void showPreview(shownSnapshot, 'text') },
          { label: '图像预览', run: () => void showPreview(shownSnapshot, 'image') }],
      ]} />}
    </>}
  />
}
