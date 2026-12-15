import { CheckCircle2, CircleX, Clock3, Info, Save, SlidersHorizontal, Trash2 } from 'lucide-react'
import {
  type LineDetectability,
  type SpectralLine,
  type SpectralLineInput,
  type SpectralLineOptions
} from '../../api'
import { NumericInput as EmptyableNumberInput } from '../../components/NumericInput'
import { NumberField } from './NumberField'
import { StandardPointsGrid } from './StandardPointsGrid'
import { AnalysisUnitSelect } from '../../components/AnalysisUnitSelect'
import { convertLineUnit, decimalLimit } from '../../components/analysisUnits'
import { lineTypeLabel } from './spectralLineDraft'

// 父页面统一持有草稿、选中项和请求状态。
type PanelProps = {
  copying: boolean
  invalidFields: readonly string[]
  errorId: string
  exposureEnabled: boolean
  singleFrameExposure: boolean
  importedStandards: boolean
  frameCount: number
  listCollapsed: boolean
  setListCollapsed: React.Dispatch<React.SetStateAction<boolean>>
  creating: boolean
  manualAngles: number[]
  selected: SpectralLine | null
  isBaseline: boolean
  canWrite: boolean
  move: (line: SpectralLine, offset: number) => void
  busy: boolean
  movable: SpectralLine[]
  toggle: (line: SpectralLine) => void
  remove: (line: SpectralLine) => void
  draft: SpectralLineInput
  setLineType: (lineType: SpectralLineInput["line_type"]) => void
  updateDraft: <K extends keyof SpectralLineInput>(key: K, value: SpectralLineInput[K]) => void
  options: SpectralLineOptions | null
  setDraft: React.Dispatch<React.SetStateAction<SpectralLineInput>>
  detectability: LineDetectability | null
  backgroundLines: SpectralLine[]
  alignmentLines: SpectralLine[]
  internalLines: SpectralLine[]
  save: () => Promise<void>
}

export function SpectralLineEditor({
  copying,
  invalidFields,
  errorId,
  exposureEnabled,
  singleFrameExposure,
  importedStandards,
  frameCount,
  listCollapsed,
  setListCollapsed,
  creating,
  manualAngles,
  selected,
  isBaseline,
  canWrite,
  move,
  busy,
  movable,
  toggle,
  remove,
  draft,
  setLineType,
  updateDraft,
  options,
  setDraft,
  detectability,
  backgroundLines,
  alignmentLines,
  internalLines,
  save,
}: PanelProps) {
  const validation = (field: string, ...relatedFields: string[]) => {
    const invalid = [field, ...relatedFields].some(key => invalidFields.includes(key))
    return { 'data-line-field': field, 'aria-invalid': invalid || undefined, 'aria-describedby': invalid ? errorId : undefined }
  }
  return (
    <section className="surface spectral-editor-surface">
      <div className="surface-heading">
        <button
          className="secondary-button spectral-list-toggle"
          aria-controls="method-spectral-list"
          aria-expanded={!listCollapsed}
          onClick={() => setListCollapsed(!listCollapsed)}
        >
          <SlidersHorizontal size={14} />
          {listCollapsed ? '展开谱线清单' : '收起清单'}
        </button>
        <div>
          <h2>
            {creating
              ? '添加谱线'
              : selected
                ? `${selected.element} ${selected.wavelength_nm.toFixed(4)} nm`
                : '选择谱线'}
          </h2>
        </div>
        {selected && !isBaseline && canWrite && !copying && (
          <div className="line-toolbar">
            <button
              className="icon-button compact"
              title="上移"
              onClick={() => move(selected, -1)}
              disabled={busy || movable[0]?.id === selected.id}
            >
              ↑
            </button>
            <button
              className="icon-button compact"
              title="下移"
              onClick={() => move(selected, 1)}
              disabled={busy || movable[movable.length - 1]?.id === selected.id}
            >
              ↓
            </button>
            <button
              className="icon-button compact"
              title={selected.enabled ? '停用' : '启用'}
              onClick={() => toggle(selected)}
              disabled={busy}
            >
              {selected.enabled ? '●' : '○'}
            </button>
            <button
              className="icon-button compact danger"
              title="删除"
              onClick={() => remove(selected)}
              disabled={busy}
            >
              <Trash2 size={14} />
            </button>
          </div>
        )}
      </div>
      {!selected && !creating ? (
        <div className="method-empty compact">
          <SlidersHorizontal size={25} />
          <p>选择一条谱线查看完整参数。</p>
        </div>
      ) : isBaseline ? (
        <section aria-label="参考基线摘要">
          <div className="baseline-notice">
            <Info size={16} />
            <span>参考基线只读。如需修改，请前往“方法管理与参数”。</span>
          </div>
          <dl className="baseline-values">
            <div><dt>基线波长</dt><dd>{draft.wavelength_nm.toFixed(4)} nm</dd></div>
            <div><dt>实际波长</dt><dd>{(draft.actual_wavelength_nm ?? draft.wavelength_nm).toFixed(4)} nm</dd></div>
            <div><dt>线宽</dt><dd>{draft.scan_width_points} 点</dd></div>
            <div><dt>单位</dt><dd>{draft.unit || '—'}</dd></div>
          </dl>
          <div className={`detectability-card ${detectability == null ? 'checking' : detectability.detectable ? 'detectable' : 'undetectable'}`}>
            <strong>CCD 落点</strong>
            <span>{detectability?.detectable
              ? `${detectability.ccd_label} · 点位 ${detectability.point_index} · 角度位 ${detectability.angle_slot}${detectability.angle_deg == null ? '' : ` (${detectability.angle_deg}°)`}`
              : detectability?.message ?? '正在计算 CCD 落点…'}</span>
          </div>
          <dl className="baseline-values baseline-parameters">
            <div><dt>状态</dt><dd>{draft.enabled ? '启用' : '停用'}{draft.critical_band && ' · 关键波段'}</dd></div>
            <div><dt>背景位置</dt><dd>{draft.background_offset_points} 点</dd></div>
            <div><dt>峰值方式</dt><dd>{draft.peak_mode === 'gaussian' ? '高斯曲线' : '最大值'}</dd></div>
            <div><dt>峰宽</dt><dd>{draft.peak_width_points} 点</dd></div>
            <div><dt>小数位数</dt><dd>{draft.decimal_places}</dd></div>
            <div><dt>峰值下限</dt><dd>{draft.lower_peak}</dd></div>
            <div><dt>最小峰比</dt><dd>{draft.minimum_peak_ratio}</dd></div>
            <div><dt>优先级</dt><dd>{draft.priority}</dd></div>
          </dl>
        </section>
      ) : (
        <>
          <div className="spectral-form-grid">
            {creating && manualAngles.length > 1 && <label className="field"><span>归属转角</span>
              <select aria-label="新增谱线归属转角" value={draft.new_line_angle_deg ?? ''} disabled={!canWrite}
                onChange={event => updateDraft('new_line_angle_deg', event.target.value === '' ? undefined : Number(event.target.value))}>
                <option value="">请选择转角</option>
                {manualAngles.map((angle, index) => <option key={index} value={angle}>{angle}°</option>)}
              </select>
            </label>}
            <section className="spectral-exposure-block" aria-label="谱线曝光区间">
              <h3>谱线曝光区间</h3>
              <p className="method-exposure-help">{exposureEnabled
                ? `分别设置每条谱线使用的帧，范围为 1–${frameCount}。${singleFrameExposure ? '起始帧和结束帧可以相同。' : '至少连续两帧。'}未单独指定时使用完整采集区间。`
                : '当前为简单均值，逐线曝光区间不参与计算。可在方法参数中开启“区间曝光”。'}</p>
              <label className="field"><span>曝光起始帧</span>
                <EmptyableNumberInput {...validation('exposure_start_frame')} min="1" max={frameCount} value={draft.exposure_start_frame ?? 1}
                  disabled={!canWrite || busy || !exposureEnabled} onValueChange={(value) => setDraft((previous) =>
                    value === (previous.exposure_start_frame ?? 1) ? previous : ({
                    ...previous, exposure_start_frame: value, exposure_end_frame: previous.exposure_end_frame ?? frameCount
                  }))} />
              </label>
              <label className="field"><span>曝光结束帧</span>
                <EmptyableNumberInput {...validation('exposure_end_frame')} min="1" max={frameCount} value={draft.exposure_end_frame ?? frameCount}
                  disabled={!canWrite || busy || !exposureEnabled} onValueChange={(value) => setDraft((previous) =>
                    value === (previous.exposure_end_frame ?? frameCount) ? previous : ({
                    ...previous, exposure_start_frame: previous.exposure_start_frame ?? 1, exposure_end_frame: value
                  }))} />
              </label>
            </section>
            <label className="field">
              <span>谱线类型</span>
              <select
                {...validation('line_type')}
                value={draft.line_type}
                onChange={(event) => setLineType(event.target.value as SpectralLineInput['line_type'])}
                disabled={!canWrite}
              >
                <option value="analysis">分析线</option>
                <option value="internal_standard">内标线</option>
                <option value="positioning">定位线</option>
              </select>
            </label>
            <label className="field">
              <span>元素</span>
              <select
                {...validation('element')}
                value={draft.element}
                onChange={(event) => updateDraft('element', event.target.value)}
                disabled={!canWrite}
              >
                {options?.element_symbols.map((element) => (
                  <option key={element}>{element}</option>
                ))}
              </select>
            </label>
            <NumberField
              {...validation('wavelength_nm')}
              label="理论波长 (nm)"
              value={draft.wavelength_nm}
              min={160}
              max={800}
              step="any"
              disabled={!canWrite}
              onChange={(value) =>
                setDraft((previous) => ({
                  ...previous,
                  wavelength_nm: value,
                  actual_wavelength_nm:
                    previous.actual_wavelength_nm === previous.wavelength_nm ? value : previous.actual_wavelength_nm
                }))
              }
            />
            <NumberField
              {...validation('actual_wavelength_nm')}
              label="实际波长 (nm)"
              value={draft.actual_wavelength_nm ?? draft.wavelength_nm}
              min={160}
              max={800}
              step="any"
              disabled={!canWrite}
              onChange={(value) => updateDraft('actual_wavelength_nm', value)}
            />
          </div>
          <div
            className={`detectability-card ${detectability == null ? 'checking' : detectability.detectable ? 'detectable' : 'undetectable'}`}
          >
            <span className="detect-icon">
              {detectability?.detectable ? (
                <CheckCircle2 size={18} />
              ) : detectability ? (
                <CircleX size={18} />
              ) : (
                <Clock3 size={18} />
              )}
            </span>
            <div>
              <strong>
                {detectability?.detectable
                  ? '当前条件可检测'
                  : detectability
                    ? '当前条件不可检测'
                    : '正在检查检测条件'}
              </strong>
              <span>
                {detectability?.detectable
                  ? `${detectability.ccd_label} · 点位 ${detectability.point_index} · 角度位 ${detectability.angle_slot}${detectability.angle_deg == null ? '' : ` (${detectability.angle_deg}°)`}`
                  : (detectability?.message ?? '正在计算 CCD 落点…')}
              </span>
            </div>
            <code hidden>{detectability?.reason_code ?? 'checking'}</code>
          </div>
          <div className="spectral-toggle-grid">
            <label>
              <input
                {...validation('enabled')}
                type="checkbox"
                checked={draft.enabled}
                onChange={(event) => updateDraft('enabled', event.target.checked)}
                disabled={!canWrite}
              />
              <span>
                <strong>启用谱线</strong>
                <small>停用后不参与后续分析</small>
              </span>
            </label>
            <label>
              <input
                {...validation('critical_band')}
                type="checkbox"
                checked={draft.critical_band}
                onChange={(event) => updateDraft('critical_band', event.target.checked)}
                disabled={!canWrite}
              />
              <span>
                <strong>关键波段</strong>
                <small>随方法版本固化</small>
              </span>
            </label>
          </div>

          <div className="spectral-section-title">
            <strong>内标与定位</strong>
          </div>
          <div className="spectral-form-grid">
            <label className="field">
              <span>定位谱线</span>
              <select
                {...validation('alignment_line_id')}
                value={draft.alignment_line_id ?? ''}
                onChange={(event) => updateDraft('alignment_line_id', event.target.value || null)}
                disabled={!canWrite}
              >
                <option value="">参考线定位</option>
                {alignmentLines.map((line) => (
                  <option key={line.id} value={line.id}>
                    {lineTypeLabel[line.line_type]} · {line.element} {line.wavelength_nm.toFixed(4)}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>内标谱线</span>
              <select
                {...validation('internal_standard_line_id', 'internal_standard_mode', 'background_line_id')}
                value={draft.internal_standard_mode === 'line' ? `line:${draft.internal_standard_line_id ?? ''}` : draft.internal_standard_mode}
                onChange={(event) => {
                  const value = event.target.value
                  setDraft((previous) => ({
                    ...previous,
                    internal_standard_mode: value.startsWith('line:') ? 'line' : value as 'none' | 'background',
                    internal_standard_line_id: value.startsWith('line:') ? value.slice(5) || null : null,
                    background_line_id: value === 'background'
                      ? previous.background_line_id ?? backgroundLines[0]?.id ?? null
                      : previous.background_line_id
                  }))
                }}
                disabled={!canWrite || draft.line_type !== 'analysis'}
              >
                <option value="none">无内标</option>
                <option value="background">背景做内标</option>
                {draft.internal_standard_mode === 'line' && !internalLines.some((line) => line.id === draft.internal_standard_line_id) &&
                  <option value={`line:${draft.internal_standard_line_id ?? ''}`} disabled>原内标谱线（当前不可用）</option>}
                {internalLines.map((line) => <option key={line.id} value={`line:${line.id}`}>
                  {line.element} {line.wavelength_nm.toFixed(4)}
                </option>)}
              </select>
            </label>
          </div>

          <div className="spectral-section-title">
            <strong>峰值、拟合与结果规则</strong>
          </div>
          <div className="spectral-form-grid dense">
            <NumberField
              {...validation('scan_width_points')}
              label="扫描点数"
              value={draft.scan_width_points}
              min={5}
              max={31}
              disabled={!canWrite}
              onChange={(value) => updateDraft('scan_width_points', value)}
            />
            <NumberField
              {...validation('background_offset_points')}
              label="背景位置"
              value={draft.background_offset_points}
              min={-100}
              max={100}
              disabled={!canWrite}
              onChange={(value) => updateDraft('background_offset_points', value)}
            />
            <label className="field">
              <span>峰值方式</span>
              <select
                {...validation('peak_mode')}
                value={draft.peak_mode}
                onChange={(event) =>
                  setDraft((previous) => ({
                    ...previous,
                    peak_mode: event.target.value as SpectralLineInput['peak_mode'],
                    peak_width_points:
                      event.target.value === 'max_single_point' ? 1 : Math.max(3, previous.peak_width_points | 1)
                  }))
                }
                disabled={!canWrite}
              >
                <option value="max_single_point">最大值</option>
                <option value="gaussian">高斯曲线</option>
              </select>
            </label>
            <NumberField
              {...validation('peak_width_points')}
              label="计算点数"
              value={draft.peak_width_points}
              min={1}
              max={9}
              step={draft.peak_mode === 'gaussian' ? 2 : 1}
              disabled={!canWrite || draft.peak_mode === 'max_single_point'}
              onChange={(value) => updateDraft('peak_width_points', value)}
            />
            <label className="field">
              <span>拟合方式</span>
              <select
                {...validation('fit_mode')}
                value={draft.fit_mode}
                onChange={(event) => updateDraft('fit_mode', event.target.value as SpectralLineInput['fit_mode'])}
                disabled={!canWrite}
              >
                <option value="linear">直线函数</option>
                <option value="quadratic">二次曲线</option>
                <option value="cubic">三次曲线</option>
                <option value="spline">样条函数</option>
              </select>
            </label>
            <label className="toggle-row compact-toggle">
              <input {...validation('coordinate_type')} type="checkbox" checked={draft.coordinate_type === 'logarithmic'}
                onChange={(event) => updateDraft('coordinate_type', event.target.checked ? 'logarithmic' : 'normal')}
                disabled={!canWrite} />
              <strong>对数坐标</strong>
            </label>
            <AnalysisUnitSelect label="单位" value={draft.unit} disabled={!canWrite}
              validation={validation('unit')}
              onChange={(unit) => setDraft((previous) => convertLineUnit(previous, unit))} />
            <NumberField
              {...validation('decimal_places')}
              label="小数位数"
              value={draft.decimal_places}
              min={0}
              max={decimalLimit(draft.unit)}
              disabled={!canWrite}
              onChange={(value) => updateDraft('decimal_places', value)}
            />
            <NumberField
              {...validation('lower_peak')}
              label="最低峰值"
              value={draft.lower_peak}
              min={100}
              max={600}
              disabled={!canWrite}
              onChange={(value) => updateDraft('lower_peak', value)}
            />
            <NumberField
              {...validation('minimum_peak_ratio')}
              label="最小倍数"
              value={draft.minimum_peak_ratio}
              min={1.1}
              max={2.5}
              step={0.1}
              disabled={!canWrite}
              onChange={(value) => updateDraft('minimum_peak_ratio', value)}
            />
          </div>

          {draft.line_type === 'analysis' && (
            <StandardPointsGrid key={selected?.id ?? 'new'} points={draft.standard_points}
              unit={draft.unit} imported={importedStandards} canWrite={canWrite && !isBaseline} busy={busy}
              invalidFields={invalidFields} errorId={errorId}
              onChange={(points) => updateDraft('standard_points', points)} />
          )}
          {canWrite && !copying && (
            <div className="spectral-savebar">
              <span>顶部“保存”会同时保存方法参数和当前谱线。单独保存谱线只更新草稿。</span>
              <button className="primary-button" onClick={save} disabled={busy || !detectability?.detectable ||
                (creating && manualAngles.length > 1 && draft.new_line_angle_deg == null)}>
                <Save size={15} />
                {creating ? '添加谱线' : '保存谱线'}
              </button>
            </div>
          )}
        </>
      )}
    </section>
  )
}
