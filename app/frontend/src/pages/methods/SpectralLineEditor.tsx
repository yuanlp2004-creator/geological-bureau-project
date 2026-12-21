import { ArrowRight, ArrowUpRight, DraftingCompass, Info, SlidersHorizontal, Timer } from 'lucide-react'
import {
  type LineDetectability,
  type SpectralLine,
  type SpectralLineInput,
  type SpectralLineOptions
} from '../../api'
import { NumericInput as EmptyableNumberInput } from '../../components/NumericInput'
import { NumberField } from './NumberField'
import { StandardPointsGrid } from './StandardPointsGrid'
import { decimalLimit } from '../../components/analysisUnits'
import { roundHalfEven } from '../../components/legacyObservation'
import { lineTypeLabel } from './spectralLineDraft'

// 旧版 Step2Point 先取最近的整点，ToString 再将 CCD 和点位转成从 1 开始的编号。
function ccdPosition(result: LineDetectability | null) {
  if (!result?.detectable || result.ccd_index == null || result.point_index == null) return null
  return `(${result.ccd_index + 1}, ${roundHalfEven(result.point_index) + 1})`
}

function WavePoint({ result, label }: { result: LineDetectability | null; label: string }) {
  const point = ccdPosition(result)
  return <span className="spectral-point" title={point ? `${label}波长（CCD 编号, 点位）` : undefined}>
    {point ?? result?.message ?? `正在计算${label}落点…`}
  </span>
}

// 父页面统一持有草稿、选中项和请求状态。
type PanelProps = {
  invalidFields: readonly string[]
  errorId: string
  exposureEnabled: boolean
  singleFrameExposure: boolean
  importedStandards: boolean
  frameCount: number
  meanRange?: { start_frame: number; end_frame: number }
  creating: boolean
  manualAngles: number[]
  selected: SpectralLine | null
  isBaseline: boolean
  canWrite: boolean
  busy: boolean
  draft: SpectralLineInput
  setLineType: (lineType: SpectralLineInput["line_type"]) => void
  updateDraft: <K extends keyof SpectralLineInput>(key: K, value: SpectralLineInput[K]) => void
  options: SpectralLineOptions | null
  setDraft: React.Dispatch<React.SetStateAction<SpectralLineInput>>
  detectability: LineDetectability | null
  theoreticalPosition: LineDetectability | null
  onFollow: (line: SpectralLine) => void
  backgroundLines: SpectralLine[]
  alignmentLines: SpectralLine[]
  internalLines: SpectralLine[]
}

export function SpectralLineEditor({
  invalidFields,
  errorId,
  exposureEnabled,
  singleFrameExposure,
  importedStandards,
  frameCount,
  meanRange,
  creating,
  manualAngles,
  selected,
  isBaseline,
  canWrite,
  busy,
  draft,
  setLineType,
  updateDraft,
  options,
  setDraft,
  detectability,
  theoreticalPosition,
  onFollow,
  backgroundLines,
  alignmentLines,
  internalLines,
}: PanelProps) {
  const internal = draft.internal_standard_mode === 'line'
    ? internalLines.find(line => line.id === draft.internal_standard_line_id)
    : draft.internal_standard_mode === 'background' ? backgroundLines[0] : undefined
  const alignment = alignmentLines.find(line => line.id === draft.alignment_line_id)
  const follow = (line: SpectralLine | undefined, label: string) => line && (
    <button type="button" className="spectral-follow" disabled={busy} onClick={() => onFollow(line)}
      aria-label={`查看${label} ${line.element} ${line.wavelength_nm.toFixed(4)}`} title={`查看${label}`}>
      <ArrowUpRight size={15} />
    </button>
  )
  const validation = (field: string, ...relatedFields: string[]) => {
    const invalid = [field, ...relatedFields].some(key => invalidFields.includes(key))
    return { 'data-line-field': field, 'aria-invalid': invalid || undefined, 'aria-describedby': invalid ? errorId : undefined }
  }
  return (
    <section className="surface spectral-editor-surface">
      {!selected && !creating ? (
        <div className="method-empty compact">
          <SlidersHorizontal size={25} />
          <p>选择一条谱线查看完整参数。</p>
        </div>
      ) : isBaseline ? (
        <section aria-label="参考基线摘要">
          <div className="baseline-notice">
            <Info size={16} />
            <span>基线波长和扫描宽度可在“方法管理与参数”的“谱板参数”中修改。</span>
          </div>
          <dl className="baseline-values">
            <div><dt>基线波长</dt><dd>{draft.wavelength_nm.toFixed(4)} nm</dd></div>
            <div><dt>实际波长</dt><dd>{(draft.actual_wavelength_nm ?? draft.wavelength_nm).toFixed(4)} nm</dd></div>
            <div><dt>线宽</dt><dd>{draft.scan_width_points} 点</dd></div>
            <div><dt>角度位</dt><dd>{detectability?.angle_slot ?? '—'}{detectability?.angle_deg == null ? '' : ` (${detectability.angle_deg}°)`}</dd></div>
          </dl>
          <div className={`detectability-card ${detectability == null ? 'checking' : detectability.detectable ? 'detectable' : 'undetectable'}`}>
            <strong>CCD 落点</strong>
            <span>{ccdPosition(detectability) ?? detectability?.message ?? '正在计算 CCD 落点…'}</span>
          </div>
          <dl className="baseline-values baseline-parameters">
            <div><dt>关键波段</dt><dd>{draft.critical_band ? '是' : '否'}</dd></div>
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
          <div className={`spectral-identity${creating ? ' creating' : ''}`}>
            <div className="spectral-symbol">
              {creating ? (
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
              ) : (
                <strong className="spectral-element" {...validation('element')}>{draft.element}</strong>
              )}
            </div>
            {creating && manualAngles.length > 1 && <label className="field"><span>归属转角</span>
              <select aria-label="新增谱线归属转角" value={draft.new_line_angle_deg ?? ''} disabled={!canWrite}
                onChange={event => updateDraft('new_line_angle_deg', event.target.value === '' ? undefined : Number(event.target.value))}>
                <option value="">请选择转角</option>
                {manualAngles.map((angle, index) => <option key={index} value={angle}>{angle}°</option>)}
              </select>
            </label>}
            <div className="spectral-wave">
              {creating ? (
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
              ) : (
                <div className="spectral-theory">
                  <span>理论波长</span>
                  <strong {...validation('wavelength_nm')} title={`${draft.wavelength_nm} nm`}>{draft.wavelength_nm.toFixed(4)}</strong>
                  <small>nm</small>
                </div>
              )}
              <WavePoint result={theoreticalPosition} label="理论" />
            </div>
            {!creating && <ArrowRight className="spectral-direction" size={16} aria-hidden="true" />}
            <div className="spectral-wave">
              <label className="field spectral-actual">
                <span>实际波长</span>
                <EmptyableNumberInput aria-label="实际波长 (nm)" {...validation('actual_wavelength_nm')}
                  value={draft.actual_wavelength_nm ?? draft.wavelength_nm}
                  min={160} max={800} step="any" disabled={!canWrite}
                  onValueChange={value => updateDraft('actual_wavelength_nm', value)} />
                <span aria-hidden="true">nm</span>
              </label>
              <WavePoint result={detectability} label="实际" />
            </div>
            <div className="spectral-meta">
              <div className={`detectability-card ${detectability == null ? 'checking' : detectability.detectable ? 'detectable' : 'undetectable'}`}>
                <DraftingCompass size={14} aria-hidden="true" />
                {detectability?.detectable ? <>
                  {creating && <strong>当前条件可检测</strong>}
                  <span>角度位 {detectability.angle_slot ?? '—'}{detectability.angle_deg == null ? '' : ` (${detectability.angle_deg}°)`}</span>
                </> : <strong>{detectability ? '当前条件不可检测' : '正在检查检测条件'}</strong>}
                <code hidden>{detectability?.reason_code ?? 'checking'}</code>
              </div>
              {!exposureEnabled && <div className="spectral-frame-range" title="简单均值采用所属转角的保存范围">
                <Timer size={14} aria-hidden="true" />曝光 <strong>{meanRange?.start_frame ?? 1}–{meanRange?.end_frame ?? frameCount} 帧</strong>
              </div>}
            </div>
          </div>
          {exposureEnabled && <section className="spectral-exposure-block" aria-label="谱线曝光区间"
            title={`1–${frameCount} 帧，${singleFrameExposure ? '可单帧' : '至少两帧'}`}>
            <label className="field"><span>曝光起始</span>
              <EmptyableNumberInput aria-label="曝光起始帧" {...validation('exposure_start_frame')} min="1" max={frameCount} value={draft.exposure_start_frame ?? 1}
                disabled={!canWrite || busy} onValueChange={(value) => setDraft((previous) =>
                  value === (previous.exposure_start_frame ?? 1) ? previous : ({
                  ...previous, exposure_start_frame: value, exposure_end_frame: previous.exposure_end_frame ?? frameCount
                }))} />
            </label>
            <label className="field"><span>曝光结束</span>
              <EmptyableNumberInput aria-label="曝光结束帧" {...validation('exposure_end_frame')} min="1" max={frameCount} value={draft.exposure_end_frame ?? frameCount}
                disabled={!canWrite || busy} onValueChange={(value) => setDraft((previous) =>
                  value === (previous.exposure_end_frame ?? frameCount) ? previous : ({
                  ...previous, exposure_start_frame: previous.exposure_start_frame ?? 1, exposure_end_frame: value
                }))} />
            </label>
          </section>}
          <h3 className="spectral-measure-heading">测量参数</h3>
          <div className="spectral-form-grid">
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
            <div className="spectral-checks">
              <label>
                <input {...validation('coordinate_type')} type="checkbox" checked={draft.coordinate_type === 'logarithmic'}
                  onChange={(event) => updateDraft('coordinate_type', event.target.checked ? 'logarithmic' : 'normal')}
                  disabled={!canWrite || draft.line_type !== 'analysis'} />
                对数坐标
              </label>
              <label title="样品摄谱时优先采集该谱线所在的转角">
                <input {...validation('critical_band')} type="checkbox" checked={draft.critical_band}
                  onChange={event => updateDraft('critical_band', event.target.checked)} disabled={!canWrite} />
                关键波段
              </label>
            </div>
            <div className="spectral-link">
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
                    {line.order} · {line.element} {line.wavelength_nm.toFixed(4)}
                  </option>)}
                </select>
              </label>
              {follow(internal, '内标谱线')}
            </div>
            <div className="spectral-link">
              <label className="field">
                <span>定位谱线</span>
                <select
                  {...validation('alignment_line_id')}
                  value={draft.alignment_line_id ?? ''}
                  onChange={(event) => updateDraft('alignment_line_id', event.target.value || null)}
                  disabled={!canWrite || draft.line_type !== 'analysis'}
                >
                  <option value="">参考线定位</option>
                  {alignmentLines.map((line) => (
                    <option key={line.id} value={line.id} title={lineTypeLabel[line.line_type]}>
                      {line.order} · {line.element} {line.wavelength_nm.toFixed(4)}
                    </option>
                  ))}
                </select>
              </label>
              {follow(alignment, '定位谱线')}
            </div>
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
              disabled={!canWrite || draft.line_type === 'positioning'}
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
            <label className="field">
              <span>拟合方式</span>
              <select
                {...validation('fit_mode')}
                value={draft.fit_mode}
                onChange={(event) => updateDraft('fit_mode', event.target.value as SpectralLineInput['fit_mode'])}
                disabled={!canWrite || draft.line_type !== 'analysis'}
              >
                <option value="linear">直线函数</option>
                <option value="quadratic">二次曲线</option>
                <option value="cubic">三次曲线</option>
                <option value="spline">样条函数</option>
              </select>
            </label>
            <NumberField
              {...validation('decimal_places')}
              label="小数位数"
              value={draft.decimal_places}
              min={0}
              max={decimalLimit(draft.unit)}
              disabled={!canWrite || draft.line_type !== 'analysis'}
              onChange={(value) => updateDraft('decimal_places', value)}
            />
          </div>

          {draft.line_type === 'analysis' && (
            <StandardPointsGrid key={selected?.id ?? 'new'} points={draft.standard_points}
              unit={draft.unit} imported={importedStandards} canWrite={canWrite && !isBaseline} busy={busy}
              invalidFields={invalidFields} errorId={errorId}
              onChange={(points) => updateDraft('standard_points', points)} />
          )}
        </>
      )}
    </section>
  )
}
