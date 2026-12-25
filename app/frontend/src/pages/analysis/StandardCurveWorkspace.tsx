import { useRef, useState, type ReactNode } from 'react'
import { RefreshCw } from 'lucide-react'
import type { AnalysisCurveSnapshot, AnalysisRun } from '../../api'
import type { AnalysisCurveLine, AnalysisCurvePoint, AnalysisValueRange } from '../../api/analysis'
import { nudgeStandardIntensity } from '../../components/legacyObservation'
import { ContextMenu, useContextMenu } from '../../components/ContextMenu'
import { CurveChart, curveChartLimits } from './CurveChart'
import { CurveResiduals } from './CurveResiduals'
import { CurveReferencePreview, type CurveReferenceCalibration } from './CurveReferencePreview'
import { SampleAnalysisValue } from './SampleAnalysisValue'
import { canToggleCurvePoint, computeCurveKpis, formatCurveNumber as displayNumber, relativeErrorTier } from './standardCurveModel'

export const fitModes = {
  linear: '直线函数',
  quadratic: '二次曲线',
  cubic: '三次曲线',
  spline: '样条函数',
}

export const pointNumber = (index: number) => index.toString(16).toUpperCase()
function pointSource(point: AnalysisCurvePoint) {
  if (point.unused_reason === 'duplicate_standard') return `${point.name} 有多组同名标样，请先选择来源`
  if (point.unused_reason === 'stored_standard') return `${point.name} 沿用已保存强度，本批同名标样仅供复核`
  if (point.source === 'stored_standard') return `${point.name} 沿用已保存强度`
  const group = point.qc_group
  if (!group) return point.name
  const position = typeof group.sample_group_position === 'number' ? ` · 第 ${group.sample_group_position + 1} 组` : ''
  return `${point.name} · 任务 ${group.acquisition_task_id}${position} · ${group.effective_count} 次有效重复`
}
export const standardCurveLineLabel = (line: Pick<AnalysisCurveLine, 'element' | 'wavelength_nm'>) =>
  `${line.element}  ${line.wavelength_nm.toFixed(4)}`

export type StandardCurveAdjustment =
  | { action: 'set_fit'; fit_mode: AnalysisCurveSnapshot['fit_mode']; reason: string }
  | { action: 'set_active'; point_index: number; active: boolean; reason: string }
  | { action: 'adjust'; point_index: number; adjusted_intensity: number; reason: string }
  | { action: 'restore'; point_index: number; reason: string }
  | { action: 'restore_all'; restore_activation: false; reason: string }

export type CurveSamplePreview = AnalysisValueRange & {
  sample_name: string
  intensity: number | null
  calculated_value: number | null
  management_sample?: boolean
}

export type CorrectionControls = {
  selectedPoint: number
  selectPoint: (index: number) => void
  canTogglePoint: (item: AnalysisCurvePoint) => boolean
  togglePoint: (index: number, active: boolean) => void
  currentFit: boolean
}
export type CurveCorrections = {
  open: boolean
  toggle: (open: boolean) => void
  render: (controls: CorrectionControls) => ReactNode
}

type WorkspaceProps = {
  line: Pick<AnalysisCurveLine, 'element' | 'wavelength_nm' | 'unit'> & { decimal_places?: number }
  workspace: Pick<AnalysisCurveLine['workspace'], 'points' | 'fit_mode' | 'coordinate_type'>
  profile: AnalysisRun['calculation_profile']
  shownSnapshot?: AnalysisCurveSnapshot
  previousSnapshot?: AnalysisCurveSnapshot
  currentFit: boolean
  canEdit: boolean
  fit: () => void
  adjust: (payload: StandardCurveAdjustment, message: string, refit?: boolean) => void
  samplePreview: CurveSamplePreview[]
  referenceCalibration?: CurveReferenceCalibration
  toolbar?: ReactNode
  corrections?: CurveCorrections
  status?: string
  fitBlock?: string
}

export function StandardCurveWorkspace({
  line, workspace, profile, shownSnapshot, previousSnapshot, currentFit, canEdit, fit, adjust, samplePreview, referenceCalibration,
  toolbar, corrections, status, fitBlock,
}: WorkspaceProps) {
  const { points, coordinate_type: coordinate } = workspace
  const [selection, setSelectedPoint] = useState<number | undefined>()
  const [hoveredPoint, setHoveredPoint] = useState<number | null>(null)
  const menu = useContextMenu<number>()
  const [ruler, setRuler] = useState<1 | 5>(5)
  const [tab, setTab] = useState<'standards' | 'samples'>('standards')
  const chartHost = useRef<HTMLDivElement>(null)
  const point = points.find((item) => item.point_index === selection) ?? points[0]
  const selectedPoint = point?.point_index ?? 0
  const legacy = profile === 'legacy_2_0_2'
  const logarithmic = coordinate === 'logarithmic'
  const fitForChart = shownSnapshot?.coordinate_type === coordinate ? shownSnapshot : undefined
  const { correlation, activeCount, pendingFit, deltaR } =
    computeCurveKpis({ points, currentFit, shownSnapshot, previousSnapshot })
  const canTogglePoint = (item: typeof point | undefined) => canToggleCurvePoint(item, canEdit, profile, activeCount)
  const canRestorePoint = (item: typeof point) => canEdit && Boolean(item && item.adjusted_intensity !== item.original_intensity)
  const canRestoreAll = canEdit && (referenceCalibration?.canRestoreMethod ?? points.some(canRestorePoint))
  const togglePoint = (index: number, value: boolean) => {
    const item = points.find((entry) => entry.point_index === index)
    if (!canTogglePoint(item) || item?.active === value) return
    adjust({ action: 'set_active', point_index: index, active: value, reason: '修改参与拟合状态' }, '参与拟合状态已保存', true)
  }
  const restorePoint = (index: number) => adjust({ action: 'restore', point_index: index, reason: '还原当前标准点测量强度' }, '当前标准点强度已还原')
  const restoreAll = () => {
    if (referenceCalibration) {
      void referenceCalibration.apply({ action: 'restore_method', reason: '还原建方法时的标准曲线' }, '已还原标准曲线并更新分析值')
    } else {
      adjust({ action: 'restore_all', restore_activation: false, reason: '恢复全部原始标准强度' }, '全部标准点强度已还原')
    }
  }
  const menuPoint = points.find(item => item.point_index === menu.target?.data)
  const canNudge = canEdit && point?.adjusted_intensity != null
  const diagnostics = currentFit ? shownSnapshot?.diagnostics : undefined
  const label = standardCurveLineLabel(line)
  const samplesOpen = tab === 'samples' && !corrections?.open

  const nudge = (direction: -1 | 1) => {
    if (!canNudge || point?.adjusted_intensity == null) return
    const { intensityMin, intensityMax } = curveChartLimits(fitForChart, points, logarithmic, legacy)
    const height = chartHost.current?.querySelector('svg')?.getBoundingClientRect().height ?? 280
    const value = nudgeStandardIntensity(point.adjusted_intensity, [intensityMin, intensityMax], logarithmic, height, ruler, direction)
    if (value === point.adjusted_intensity || (legacy && value <= 1e-5)) return
    adjust({ action: 'adjust', point_index: selectedPoint, adjusted_intensity: value,
      reason: `按标尺 ${ruler} 微调标准点 ${point.name}` }, '标准点已微调，请重新拟合')
  }

  return (
    <div className="standard-curve-window" aria-label="标准点标尺操作" tabIndex={0} onKeyDown={(event) => {
      if (event.defaultPrevented || event.nativeEvent.isComposing || event.altKey || event.metaKey || event.shiftKey
        || (event.target as Element).closest('input, textarea, select, [contenteditable], [role="menu"], dialog')) return
      if (!event.ctrlKey && /^[0-9a-f]$/i.test(event.key)) {
        const item = points[Number.parseInt(event.key, 16)]
        if (item) {
          event.preventDefault()
          setSelectedPoint(item.point_index)
        }
      } else if (!event.ctrlKey && event.key === 'Insert') {
        event.preventDefault()
        if (!event.repeat) setRuler((value) => value === 1 ? 5 : 1)
      } else if (event.ctrlKey && (event.key === 'ArrowUp' || event.key === 'ArrowDown')) {
        event.preventDefault()
        nudge(event.key === 'ArrowUp' ? 1 : -1)
      } else if (event.ctrlKey && points.length && (event.key === 'ArrowLeft' || event.key === 'ArrowRight')) {
        event.preventDefault()
        const index = Math.max(0, points.findIndex((item) => item.point_index === selectedPoint))
        setSelectedPoint(points[(index + (event.key === 'ArrowLeft' ? -1 : 1) + points.length) % points.length].point_index)
      }
    }}>
      {menu.target && menuPoint && <ContextMenu target={menu.target} close={menu.close} label="标准点菜单" groups={[
        [{ label: '参与拟合', checked: menuPoint.active, disabled: !canTogglePoint(menuPoint), run: () => togglePoint(menuPoint.point_index, !menuPoint.active) }],
        [{ label: '强度还原', disabled: !canRestorePoint(menuPoint), run: () => restorePoint(menuPoint.point_index) },
          { label: '全部还原', disabled: !canRestoreAll, run: restoreAll }],
        ...(corrections ? [[{ label: '标准点修正与管理样适配', run: () => corrections.toggle(true) }]] : []),
      ]} />}
      <div className="standard-curve-toolbar" role="group" aria-label="标准曲线工具">
        <div className="curve-tool-group" role="group" aria-label="标准点与标尺">
          <label>标准 <select aria-label="曲线标准点" value={selectedPoint} onChange={(event) => setSelectedPoint(Number(event.target.value))}>
            {!points.length && <option value={selectedPoint}>—</option>}
            {points.map((item) => <option key={item.point_index} value={item.point_index}>{pointNumber(item.point_index)} · {item.name}</option>)}
          </select></label>
          <label>标尺 <select aria-label="标准点标尺" value={ruler} onChange={(event) => setRuler(Number(event.target.value) as 1 | 5)}>
            <option value={1}>1</option><option value={5}>5</option>
          </select></label>
          {!corrections?.open &&
            <label title={legacy && point?.active && activeCount <= 4 ? '旧版拟合至少需要四个有效标准点' : undefined}>
              <input type="checkbox" checked={point?.active ?? false} disabled={!canTogglePoint(point)} onChange={event => togglePoint(selectedPoint, event.target.checked)} />
              参与拟合
            </label>}
        </div>
        <div className="curve-tool-group" role="group" aria-label="强度还原与拟合">
          {!corrections?.open && <button type="button" disabled={!canRestorePoint(point)} onClick={() => restorePoint(selectedPoint)}>强度还原</button>}
          <button type="button" disabled={!canRestoreAll} onClick={restoreAll}>全部还原</button>
          <button type="button" disabled={!canEdit || Boolean(fitBlock)} title={fitBlock} className="curve-refit" onClick={fit}><RefreshCw aria-hidden="true" size={14} />重新拟合</button>
          <select aria-label="拟合方式" value={workspace.fit_mode} disabled={!canEdit} onChange={(event) =>
            adjust({ action: 'set_fit', fit_mode: event.target.value as AnalysisCurveSnapshot['fit_mode'], reason: '切换拟合方式' }, '拟合方式已保存', true)}>
            {Object.entries(fitModes).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </div>
        {toolbar && <div className="curve-line-tools">{toolbar}</div>}
      </div>

      <div className="standard-curve-panes">
        <section className="standard-curve-list" aria-label="标准曲线数据">
          <div className="standard-curve-tabs" role="tablist" aria-label="标准曲线数据视图">
            <button type="button" role="tab" aria-selected={!corrections?.open && tab === 'standards'}
              onClick={() => { if (corrections?.open) corrections.toggle(false); setTab('standards') }}>标准列表</button>
            <button type="button" role="tab" aria-selected={samplesOpen}
              onClick={() => { if (corrections?.open) corrections.toggle(false); setTab('samples') }}>数据预览</button>
            {corrections && <button type="button" role="tab" aria-selected={corrections.open}
              onClick={() => corrections.toggle(true)}>标准点修正</button>}
          </div>
          {referenceCalibration && <CurveReferencePreview calibration={referenceCalibration} line={line} hidden={!samplesOpen}
            coordinate={coordinate} canEdit={canEdit} snapshotId={currentFit ? shownSnapshot?.id : undefined} />}
          {!(referenceCalibration && samplesOpen) && <div className="standard-curve-table" role="tabpanel"
            aria-label={corrections?.open ? '标准点修正与管理样适配' : tab === 'standards' ? '标准列表' : '数据预览'}>
            {corrections?.open ? corrections.render({
              selectedPoint, selectPoint: setSelectedPoint, canTogglePoint, togglePoint, currentFit
            }) : tab === 'standards' ? <>
              <div className="curve-line-meta">
                <span>分析谱线 <strong>{label}</strong></span>
                <span>拟合方式 <strong>{fitModes[workspace.fit_mode]}</strong></span>
                {logarithmic && <span>对数坐标</span>}
              </div>
              <table className="curve-points"><thead><tr>{['序号', '测量强度', '修正强度', '标准含量', '校正含量', '相对误差%', '拟合'].map((label) => <th key={label}>{label}</th>)}</tr></thead>
                <tbody>{points.map((item) => {
                  const row = diagnostics?.points?.find((entry) => entry.point_index === item.point_index)
                  const digits = item.standard_value < 1 ? 6 : 3
                  const rowClass = [selectedPoint === item.point_index ? 'selected' : '', hoveredPoint === item.point_index ? 'hovered' : ''].join(' ').trim()
                  return <tr key={item.point_index} className={rowClass}
                    onPointerEnter={() => setHoveredPoint(item.point_index)} onPointerLeave={() => setHoveredPoint(null)}
                    onClick={() => setSelectedPoint(item.point_index)}
                    onContextMenu={event => { setSelectedPoint(item.point_index); menu.open(event, item.point_index) }}>
                    <td><button type="button" aria-label={`选择标准点 ${item.name}`}>{pointNumber(item.point_index)}</button></td>
                    <td title={pointSource(item)}>{item.unused_reason === 'duplicate_standard' ? '同名冲突' : displayNumber(item.original_intensity, 3)}</td>
                    <td>{displayNumber(item.adjusted_intensity, 3)}</td>
                    <td>{displayNumber(item.standard_value, digits)}</td><td>{displayNumber(row?.calculated_value, digits)}</td>
                    <td className={`curve-error-cell tier-${relativeErrorTier(row?.relative_error_percent)}`}>
                      {displayNumber(row?.relative_error_percent, 2)}
                    </td>
                    <td><span className="curve-fit-toggle">
                      <input type="checkbox" aria-label={`切换标准点 ${item.name} 参与拟合`} checked={item.active}
                        disabled={!canTogglePoint(item)} onClick={(event) => event.stopPropagation()}
                        onChange={(event) => togglePoint(item.point_index, event.target.checked)} />
                      {item.active ? '是' : '否'}
                    </span></td>
                  </tr>
                })}</tbody>
              </table>
            </> : <>
              <table><thead><tr><th>样品号</th><th>分析值 ({line.unit})</th><th>强度值</th></tr></thead>
                <tbody>{samplePreview.map((item, index) => <tr key={index}>
                  <td>{item.sample_name}</td><td><SampleAnalysisValue result={item} digits={line.decimal_places ?? 3} /></td>
                  <td>{displayNumber(item.intensity, 3)}</td></tr>)}</tbody>
              </table>
              {!samplePreview.length && <p>{currentFit ? '当前快照没有试样预览数据' : '拟合后显示试样分析值'}</p>}
            </>}
            {!referenceCalibration && !corrections?.open && tab === 'standards' && samplePreview.some(item => item.management_sample) && <>
              <p>标准样品分析结果</p>
              {samplePreview.filter((item) => item.management_sample).map((item, index) =>
                <p key={index}>{item.sample_name}　<SampleAnalysisValue result={item} digits={6} unit={line.unit} /></p>)}
            </>}
          </div>}
          <div className="standard-curve-summary" data-testid="standard-curve-kpi-bar" role="group" aria-label="拟合指标">
            <span>相关系数<strong data-testid="standard-curve-kpi-r">{displayNumber(correlation, 6)}</strong></span>
            {deltaR != null && <span data-testid="standard-curve-kpi-delta-r">ΔR = {deltaR > 0 ? '+' : ''}{displayNumber(deltaR, 6)}</span>}
            {pendingFit && <span className="curve-summary-pending" data-testid="standard-curve-kpi-pending"
              title={legacy ? '启停标准点或切换拟合方式时自动拟合，其余调整后请点击「重新拟合」' : '调整标准点或拟合条件后，请点击「重新拟合」'}>待拟合</span>}
            {currentFit && status && <span role="status">{status}</span>}
          </div>
        </section>

        <div className="standard-curve-plot" ref={chartHost}>
          <output className="standard-curve-reading">
            <span>序号 <strong>{point ? pointNumber(point.point_index) : '—'}</strong></span>
            <span>标准含量 <strong>{displayNumber(point?.standard_value, 5)}</strong></span>
            <span>测量强度 <strong>{displayNumber(point?.original_intensity, 3)}</strong></span>
            <span>修正强度 <strong>{displayNumber(point?.adjusted_intensity, 3)}</strong></span>
          </output>
          <CurveChart snapshot={fitForChart} lineLabel={label} unit={line.unit} points={points}
            logarithmic={logarithmic} legacy={legacy} selectedPoint={selectedPoint} hoveredPoint={hoveredPoint}
            onSelectPoint={setSelectedPoint} onHoverPoint={setHoveredPoint}
            onAdjustPoint={canEdit ? (index, intensity) => {
              const adjusted = points.find(item => item.point_index === index)
              if (!adjusted || adjusted.adjusted_intensity === intensity) return
              adjust({ action: 'adjust', point_index: index, adjusted_intensity: intensity,
                reason: `鼠标拖动调整标准点 ${adjusted.name} 强度` }, '标准点修正已保存，请重新拟合')
            } : undefined}
            onPointContext={(event, index) => { setSelectedPoint(index); menu.open(event, index) }} />
          <CurveResiduals points={points} diagnostics={diagnostics} selectedPoint={selectedPoint} hoveredPoint={hoveredPoint}
            onSelectPoint={setSelectedPoint} onHoverPoint={setHoveredPoint} />
        </div>
      </div>

    </div>
  )
}

