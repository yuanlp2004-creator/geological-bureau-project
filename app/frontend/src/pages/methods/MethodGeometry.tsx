import { AnalysisUnitSelect } from '../../components/AnalysisUnitSelect'
import { ChartSpline } from 'lucide-react'
import {
  api,
  ApiError,
  type MethodConditions,
  type MethodOptions
} from '../../api'
import { useId, useLayoutEffect, useRef, useState } from 'react'
import type { CcdLayoutOption, DispersionOption } from '../../api/methods'
import { NumericInput as EmptyableNumberInput } from '../../components/NumericInput'
import { formatCcdPoint } from './spectralLineDraft'

type ReferencePreview = { reference?: string; offset: string }

function useReferencePreview(token: string, conditions: MethodConditions, hasCalibration: boolean): ReferencePreview | null {
  const { ccd_layout_id, dispersion_calibration_id, reference_wavelength_nm, actual_reference_wavelength_nm } = conditions
  const [preview, setPreview] = useState<ReferencePreview | null>(null)
  useLayoutEffect(() => {
    setPreview(null)
    if (!hasCalibration) return
    let current = true
    const timer = window.setTimeout(async () => {
      try {
        const result = await api.referenceOffset(token, {
          ccd_layout_id, dispersion_calibration_id, reference_wavelength_nm, actual_reference_wavelength_nm
        })
        if (!current) return
        const { ccd_index, reference_point_index: point, point_delta, wavelength_delta_nm } = result
        setPreview({
          reference: point == null ? undefined : formatCcdPoint(ccd_index, point),
          offset: `${wavelength_delta_nm.toFixed(4)} nm (${point_delta} 点)`
        })
      } catch (error) {
        if (!current) return
        const invalid = error instanceof ApiError && error.code === 'reference_offset_outside_ccd'
        const position = invalid ? error.details as { ccd_index?: number; reference_point_index?: number } : null
        setPreview({
          reference: position?.ccd_index != null && position.reference_point_index != null
            ? formatCcdPoint(position.ccd_index, position.reference_point_index) : undefined,
          offset: invalid ? error.message : '偏移计算失败'
        })
      }
    }, 120)
    return () => {
      current = false
      window.clearTimeout(timer)
    }
  }, [token, hasCalibration, ccd_layout_id, dispersion_calibration_id, reference_wavelength_nm, actual_reference_wavelength_nm])
  return hasCalibration ? preview : { offset: '请选择色散曲线' }
}

// 父页面统一持有草稿、选中项和请求状态。
type PanelProps = {
  token: string
  hasIssue: (field: string) => boolean
  currentLayout: CcdLayoutOption | undefined
  changeCalibration: (calibrationId: number) => void
  canWrite: boolean
  options: MethodOptions | null
  currentCalibration: DispersionOption | undefined
  setCondition: <K extends keyof MethodConditions>(key: K, value: MethodConditions[K]) => void
  conditions: MethodConditions
}

export function MethodGeometry({
  token,
  hasIssue,
  currentLayout,
  changeCalibration,
  canWrite,
  options,
  currentCalibration,
  setCondition,
  conditions,
}: PanelProps) {
  const hasCalibration = !!currentCalibration?.enabled && currentCalibration.ccd_layout_id === currentLayout?.id
    && conditions.selected_ccds.length > 0
  const preview = useReferencePreview(token, conditions, hasCalibration)
  const offsetLabelId = useId()
  const pointId = useId()
  const beforeEdit = useRef(conditions)
  const changeReference = (wave: number) => {
    setCondition('reference_wavelength_nm', wave)
    // 逐字输入会经过其他波长。按 Esc 或在本次编辑中改回原值时，一并恢复原有校线结果。
    if (wave === beforeEdit.current.reference_wavelength_nm && wave !== conditions.reference_wavelength_nm) {
      setCondition('actual_reference_wavelength_nm', beforeEdit.current.actual_reference_wavelength_nm)
    }
  }
  return (
    <section
      className={`surface method-section method-geometry ${hasIssue('selected_ccds') || hasIssue('reference_wavelength_nm') || hasIssue('actual_reference_wavelength_nm') ? 'has-errors' : ''}`}
    >
      <div className="surface-heading">
        <div>
          <h2><ChartSpline size={18} aria-hidden="true" />谱板参数</h2>
        </div>
      </div>
      <div className="method-field-grid">
        <label className="field span-2">
          <span>色散曲线</span>
          <select
            aria-label="色散曲线"
            value={currentCalibration?.ccd_layout_id === currentLayout?.id && conditions.selected_ccds.length
              ? String(currentCalibration?.id ?? '') : ''}
            onChange={(event) => changeCalibration(Number(event.target.value))}
            disabled={!canWrite}
          >
            <option value="" disabled>请选择色散曲线</option>
            {options?.dispersion_calibrations.map((calibration) => (
              <option key={calibration.id} value={calibration.id} disabled={!calibration.enabled}>
                {calibration.name}{!calibration.enabled && '（已归档）'}
              </option>
            ))}
          </select>
        </label>
        <label className="field span-2 reference-wave">
          <span>基线波长 (nm)</span>
          <EmptyableNumberInput
            aria-label="基线波长 (nm)"
            aria-describedby={pointId}
            step={conditions.calculation_profile === 'legacy_2_0_2' ? 'any' : '0.0001'}
            value={conditions.reference_wavelength_nm}
            onFocus={() => { beforeEdit.current = conditions }}
            onValueChange={changeReference}
            disabled={!canWrite}
          />
          <small className="reference-point" id={pointId} title="（CCD 编号，点位）">
            {preview?.reference ?? '—'}
          </small>
        </label>
        <label className="field">
          <span>扫描宽度</span>
          <EmptyableNumberInput
            min="11"
            max="50"
            value={conditions.reference_width_points}
            onValueChange={(value) => setCondition('reference_width_points', value)}
            disabled={!canWrite}
          />
        </label>
        <div className="field">
          <span id={offsetLabelId}>基线偏移</span>
          <div className="field-with-action reference-offset-control">
            <output aria-labelledby={offsetLabelId}>
              <span>{preview?.offset ?? '计算中…'}</span>
            </output>
            <button type="button" className="secondary-button" disabled={!canWrite}
              onClick={() => setCondition('actual_reference_wavelength_nm', conditions.reference_wavelength_nm)}>偏移清零</button>
          </div>
        </div>
        <AnalysisUnitSelect label="分析单位" value={conditions.analysis_unit}
          onChange={(unit) => setCondition('analysis_unit', unit)} disabled={!canWrite} />
      </div>
    </section>
  )
}
