import { useState } from 'react'
import { pointNumber, type CorrectionControls } from './StandardCurveWorkspace'
import { type AnalysisRun } from '../../api'
import type { AnalysisCurveLine, AnalysisQcGroup } from '../../api/analysis'
import { NumericInput, reportInvalidNumericInput } from '../../components/NumericInput'

// 父页面统一持有草稿、选中项和请求状态。
type PanelProps = {
  controls: CorrectionControls
  curveLine: AnalysisCurveLine
  selected: AnalysisRun
  setAdjustments: React.Dispatch<React.SetStateAction<Record<string, number>>>
  adjustments: Record<string, number>
  canCurve: boolean
  busy: boolean
  curveAction: (
    lineId: string,
    payload: Record<string, unknown>,
    success: string,
    afterSuccess?: () => void
  ) => void
}
export function AnalysisStandards({
  controls: pointControls,
  curveLine,
  selected,
  setAdjustments,
  adjustments,
  canCurve,
  busy,
  curveAction
}: PanelProps) {
  const [controlTask, setControlTask] = useState<number | null>(null)
  const [controlValue, setControlValue] = useState(1)
  const controls =
    selected.quality.latest_snapshot?.groups.filter(
      (group) => group.line_id === curveLine.line_id && group.management_sample
    ) ?? []
  const groupKey = (group: AnalysisQcGroup) => group.sample_group_position ?? group.acquisition_task_id
  const control = controls.find((group) => groupKey(group) === controlTask) ?? controls[0]
  const adaptation = curveLine.control_adaptations?.[curveLine.control_adaptations.length - 1]
  const snapshot = curveLine.snapshots[curveLine.snapshots.length - 1]
  const { selectedPoint, selectPoint, canTogglePoint, togglePoint, currentFit } = pointControls
  return (
    <div className="analysis-matrix curve-corrections">
      {!controls.length ? <p>暂无管理样</p> : <>
        <div className="analysis-actions" aria-label="管理样适配">
          <label>
            管理样{' '}
            <select
              value={control ? groupKey(control) : ''}
              disabled={busy}
              onChange={(event) => setControlTask(Number(event.target.value))}
            >
              {controls.map((group) => (
                <option key={groupKey(group)} value={groupKey(group)}>
                  {group.sample_name} · 强度 {group.statistics.mean?.toFixed(6)}
                </option>
              ))}
            </select>
          </label>
          <label>
            给定含量 ({curveLine.unit}){' '}
            <NumericInput min={0.000001} step="any" value={controlValue} onValueChange={setControlValue} retainInvalidText />
          </label>
          <button
            className="primary-button"
            disabled={busy || !canCurve || !currentFit || !control || controlValue <= 0}
            onClick={event => {
              if (!reportInvalidNumericInput(event.currentTarget.parentElement)) return
              curveAction(
                curveLine.line_id,
                {
                  action: 'adapt_control',
                  base_snapshot_id: snapshot?.id,
                  control_task_id: control?.acquisition_task_id,
                  control_sample_group_position: control?.sample_group_position,
                  control_value: controlValue,
                  reason: `按管理样 ${control?.sample_name} 给定含量 ${controlValue} 适配标准强度`
                },
                '管理样适配已保存，请重新拟合并复核发布'
              )
            }}
          >
            适配并保存标准强度
          </button>
        </div>
        <p>
          {currentFit ? '按当前曲线适配整组标准强度，管理样回算通过后保存。保存后请重新拟合并复核发布。' : '请先拟合当前曲线，再进行管理样适配。'}
        </p>
      </>}
      {adaptation && (
        <p>
          已保存适配 #{adaptation.id}：{adaptation.snapshot.sample_name} · 倍率{' '}
          {adaptation.snapshot.factor.toFixed(6)}
          {typeof adaptation.snapshot.verified_value === 'number' && <>
            {' '}· 给定 {adaptation.snapshot.target_value} · 回算 {adaptation.snapshot.verified_value.toFixed(curveLine.decimal_places)} {curveLine.unit}
          </>}
        </p>
      )}
      <h3>标准点原始强度与修正集</h3>
      {curveLine.workspace.points.map((point) => {
        const key = `${selected.id}-${curveLine.line_id}-${point.point_index}`
        const diagnostic = currentFit && (adjustments[key] === undefined || adjustments[key] === point.adjusted_intensity)
          ? snapshot?.diagnostics.points?.find((item) => item.point_index === point.point_index) : undefined

        const clearAdjustment = () =>
          setAdjustments((current) => {
            const next = { ...current }

            delete next[key]
            return next
          })

        return <section key={point.point_index} className="curve-correction"
          data-selected={selectedPoint === point.point_index}
          onClick={() => selectPoint(point.point_index)} onFocus={() => selectPoint(point.point_index)}>
          <header><strong>{pointNumber(point.point_index)} · {point.name}</strong>
            <span>原始强度　{point.original_intensity?.toFixed(6) ?? '缺少重复均值'}</span>
          </header>
          <div className="analysis-actions">
            <label>修正强度
              <NumericInput
                step="any"
                value={adjustments[key] ?? point.adjusted_intensity ?? 0}
                disabled={busy || !canCurve || point.original_intensity == null}
                onValueChange={(value) => setAdjustments((current) => ({ ...current, [key]: value }))}
              />
            </label>
            <label className="analysis-point-active"
              title={point.active && !canTogglePoint(point) && !busy && canCurve && selected.calculation_profile === 'legacy_2_0_2'
                ? '旧版拟合至少需要四个有效标准点' : undefined}>
              <input type="checkbox" checked={point.active} disabled={!canTogglePoint(point)}
                onChange={event => togglePoint(point.point_index, event.target.checked)} />
              {point.active ? '参与拟合' : '已停用'}
            </label>
          </div>
          <p>标准值 {point.standard_value}　反算含量 {diagnostic ? diagnostic.calculated_value.toPrecision(8) : '待重新拟合'}{'　'}
            相对误差 {diagnostic?.relative_error_percent == null ? '—' : diagnostic.relative_error_percent.toFixed(4) + '%'}</p>
          <div className="analysis-actions correction-actions">
            <button
              disabled={busy || !canCurve || point.original_intensity == null}
              onClick={() =>
                curveAction(
                  curveLine.line_id,
                  {
                    action: 'adjust',
                    point_index: point.point_index,
                    adjusted_intensity: adjustments[key] ?? point.adjusted_intensity,
                    reason: `手工保存标准点 ${point.name} 修正强度`
                  },
                  '修正强度已保存到新的修正集',
                  clearAdjustment
                )
              }
            >
              保存修正
            </button>
            <button
              disabled={busy || !canCurve || point.original_intensity == null}
              onClick={() =>
                curveAction(
                  curveLine.line_id,
                  {
                    action: 'restore',
                    point_index: point.point_index,
                    reason: `恢复标准点 ${point.name} 原始强度`
                  },
                  '标准点已恢复原始强度',
                  clearAdjustment
                )
              }
            >
              恢复原始
            </button>
          </div>
        </section>
      })}
    </div>
  )
}
