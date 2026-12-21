import { Plus, RotateCw, Trash2 } from 'lucide-react'
import { type AngleExposure, type MethodConditions, type MethodOptions, type SpectralLine } from '../../api'
import { NumericInput } from '../../components/NumericInput'

export function MethodAngles({ conditions, original, lines, layoutId, canWrite, hasIssue, options, onChange }: {
  conditions: MethodConditions
  original: AngleExposure[]
  lines: SpectralLine[]
  layoutId?: number
  canWrite: boolean
  hasIssue: (field: string) => boolean
  options: MethodOptions | null
  onChange: (angles: AngleExposure[]) => void
}) {
  const angles = conditions.angle_exposures
  const partial = angles.filter(row => row.start_frame !== 1 || row.end_frame !== conditions.frame_count)
  const multiple = angles.length > 1
  const calibrations = options?.dispersion_calibrations.filter(item => item.ccd_layout_id === layoutId) ?? []
  const manual = angles.some(angle => Array.isArray(angle.line_ids))
  const owners = new Map<string, number>()
  angles.forEach((angle, index) => {
    if (Array.isArray(angle.line_ids)) for (const id of angle.line_ids) owners.set(id, owners.has(id) ? -1 : index)
  })
  const unassigned = lines.filter(line => (owners.get(line.id) ?? -1) < 0)
  const assign = (ids: string[], target: number) => {
    const selected = new Set(ids)
    onChange(angles.map((angle, index) => ({
      ...angle,
      line_ids: lines.filter(line => (selected.has(line.id) ? target : owners.get(line.id)) === index).map(line => line.id)
    })))
  }
  const update = (index: number, change: Partial<AngleExposure>) =>
    onChange(angles.map((item, position) => position === index ? { ...item, ...change } : item))
  const changeAngle = (index: number, value: number) => {
    if (angles[index].angle_deg === value) return
    const saved = original.find(item => item.angle_deg === value)
    // 改回原角度时恢复已保存的映射，保留用户已经分给其他角度的谱线。
    update(index, { angle_deg: value, ccd_indices: saved?.ccd_indices,
      dispersion_calibration_id: saved?.dispersion_calibration_id,
      line_ids: saved?.line_ids?.filter(id => !owners.has(id) || owners.get(id) === index) })
  }
  const remove = (index: number) => {
    const next = angles.filter((_, position) => position !== index)
    onChange(next.length === 1 ? [{ ...next[0], ccd_indices: undefined, dispersion_calibration_id: undefined,
      line_ids: undefined }] : next)
  }
  const add = () => onChange([...angles, {
    angle_deg: (angles[angles.length - 1]?.angle_deg ?? -10) + 10,
    storage_mode: 'averaged', start_frame: 1, end_frame: conditions.frame_count
  }])

  return (
    <section className={`surface method-section method-angle-selection ${hasIssue('angle_exposures') ? 'has-errors' : ''}`}>
      <div className="surface-heading">
        <div>
          <h2><RotateCw size={18} aria-hidden="true" />转角与存储方式</h2>
          <p>{partial.length ? `沿用历史保存范围（${partial.map(row => `${row.angle_deg}° ${row.start_frame}–${row.end_frame} 帧`).join('，')}）。`
            : `保存范围为全部采集帧（1–${conditions.frame_count}）。`}逐线曝光起止在“分析谱线”设置。</p>
        </div>
        {canWrite && <button className="secondary-button" onClick={add}>
          <Plus size={15} />添加角度
        </button>}
      </div>
      <div className="method-angle-grid">
        {angles.map((angle, index) => {
          const prefix = `angle_exposures.${index}`
          const ccds = Array.isArray(angle.ccd_indices) ? angle.ccd_indices : []
          const calibration = calibrations.find(item => item.id === Number(angle.dispersion_calibration_id)
            || item.name === angle.dispersion_calibration_id)
          return (
          <div className="method-angle-entry" role="group" aria-label={`第${index + 1}项转角配置`} key={index}>
            <span className="method-angle-number" title={`转角配置 ${index + 1}`}>{index + 1}</span>
            <label className="field"><span>转角 (°)</span>
              <NumericInput
                aria-label={`第${index + 1}项转角`}
                min="0" max="360" step="0.1" value={angle.angle_deg}
                disabled={!canWrite}
                aria-invalid={hasIssue(`${prefix}.angle_deg`)}
                onValueChange={value => changeAngle(index, value)}
              />
            </label>
            <label className="field"><span>存储方式</span>
              <select
                aria-label={`第${index + 1}项存储方式`}
                value={angle.storage_mode}
                disabled={!canWrite}
                onChange={(event) => onChange(angles.map((item, position) =>
                  position === index ? { ...item, storage_mode: event.target.value as AngleExposure['storage_mode'] } : item))}
              >
                {options?.storage_modes.map((mode) => <option key={mode.value} value={mode.value}>{mode.label}</option>)}
              </select>
            </label>
            {canWrite && <button className="icon-button compact danger"
                title="移除此角度" disabled={angles.length === 1}
                onClick={() => remove(index)}>
                <Trash2 size={14} />
              </button>}
            {multiple && <>
              <label className="field method-turn-calibration"><span>色散标定</span>
                <select aria-label={`第${index + 1}项色散标定`} disabled={!canWrite}
                  aria-invalid={hasIssue(`${prefix}.dispersion_calibration_id`)}
                  value={calibration?.id ?? ''}
                  onChange={event => update(index, { dispersion_calibration_id: Number(event.target.value) })}>
                  <option value="" disabled>请选择当前布局的标定</option>
                  {calibrations.map(item => <option key={item.id} value={item.id} disabled={!item.enabled}>
                    {item.name}{!item.enabled && '（已归档）'}
                  </option>)}
                </select>
              </label>
              <div className="method-turn-ccds" role="group" aria-label={`第${index + 1}项 CCD`}
                aria-invalid={hasIssue(`${prefix}.ccd_indices`)}>
                {conditions.selected_ccds.map(ccd => <label key={ccd}>
                  <input type="checkbox" disabled={!canWrite} checked={ccds.includes(ccd)}
                    aria-label={`第${index + 1}项 CCD ${ccd + 1}`}
                    onChange={event => update(index, { ccd_indices: conditions.selected_ccds.filter(id =>
                      id === ccd ? event.target.checked : ccds.includes(id)) })}/>CCD {ccd + 1}
                </label>)}
                {!conditions.selected_ccds.length && <span>请先启用 CCD</span>}
              </div>
            </>}
          </div>
          )
        })}
      </div>
      {multiple && lines.length > 0 && <>
        <div className="method-turn-assignment">
          <strong>谱线归属</strong>
          <span>{manual ? (unassigned.length ? `待分配 ${unassigned.length} 条` : `已分配 ${lines.length} 条`)
            : lines.length < angles.length ? '自动匹配波段。若波段重叠，请先在“分析谱线”添加谱线，再为每个转角分配谱线。'
            : '自动匹配波段，重叠时请为每条谱线指定转角'}</span>
          {canWrite && manual && <button className="secondary-button" onClick={() =>
            onChange(angles.map(angle => ({ ...angle, line_ids: undefined })))}>恢复自动匹配</button>}
          {canWrite && manual && unassigned.length > 1 && <label>将未分配谱线归入
            <select value="" onChange={event => assign(unassigned.map(line => line.id), Number(event.target.value))}>
              <option value="" disabled>选择转角</option>
              {angles.map((angle, index) => <option key={index} value={index}>{angle.angle_deg}°</option>)}
            </select>
          </label>}
        </div>
        <div className="method-turn-lines">
          {lines.map(line => {
            const name = `${line.line_type === 'baseline' ? '参考基线' : line.element} ${line.wavelength_nm} nm`
            const owner = owners.get(line.id) ?? -1
            return <label key={line.id}>
              <span title={name}>{name}</span>
              <select aria-label={`${name} 转角`} value={owner} disabled={!canWrite}
                aria-invalid={hasIssue('angle_exposures') && (owner < 0 || hasIssue(`angle_exposures.lines.${line.id}`))}
                onChange={event => assign([line.id], Number(event.target.value))}>
                <option value="-1" disabled>{manual ? '待分配' : '自动匹配'}</option>
                {angles.map((angle, index) => <option key={index} value={index}>{angle.angle_deg}°</option>)}
              </select>
            </label>
          })}
        </div>
      </>}
    </section>
  )
}
