import { useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type MouseEvent } from 'react'
import { NumericInput } from './NumericInput'
import { SpectrumPlaceholder } from './SpectrumPlaceholder'
import { SpectrumPlot, observeSpectrumPlotFrame, type SpectrumPlotCursor, type SpectrumPlotMarker } from './SpectrumPlot'
import { SpectroscopyIcon, type SpectroscopyIconName } from './SpectroscopyIcon'
import { SpectroscopyToolButton } from './SpectroscopyToolButton'
import { LegacySpectrumSurface } from './LegacySpectrumSurface'
import { LegacyCcdPicker } from './LegacyCcdPicker'
import { ObservationToolbar } from './ObservationToolbar'
import { ContextMenu, useContextMenu, type MenuGroup } from './ContextMenu'
import { spectrumMenuGroups, type CcdNavigation } from './spectrumMenu'
import type { FixedSpectrumView } from './useFixedSpectrumView'
import type { PointDetailsTarget } from './SpectrumPointDetails'
import { SpectrumPointPanel, useSpectrumPointFollow } from './SpectrumPointPanel'
import { limitSpectrumRange, spectrumAxisZoomState, spectrumZoomLevels, stepSpectrumRange, ZOOM_IN, ZOOM_OUT, type SpectrumAxis, type SpectrumViewRange } from './spectrumZoom'
import { physicalPointPixels, screenPixelWidth, ScreenWidthContext } from './screenCalibration'
import { captureViewport, type CaptureZoom, type CaptureScale } from './captureZoom'
import { displayIntensity, spectrumCoordinate } from './spectrumCoordinates'
import { lineMagnification, lineViewport } from './spectrumZoom'

export type { SpectrumViewRange } from './spectrumZoom'
type Range = SpectrumViewRange
type Props = {
  points: number[]
  wavelengths?: Array<number | null>
  ccdIndex?: number
  yAxisLabel?:string
  label: string
  pointOrigin?: 0 | 1
  markers?: SpectrumPlotMarker[]
  fitPlot?: boolean
  iconToolbar?: boolean
  classic?: boolean
  panOnStripOnly?: boolean
  captureView?: boolean
  grayscale?: boolean
  physicalScale?: { pointWidthUm?: number; screenWidthMm?: number; screenResolutionPx?: number }
  bandNavigation?: { previous: () => void; next: () => void; canPrevious: boolean; canNext: boolean }
  ccdNavigation?: CcdNavigation
  context?: { fixed: FixedSpectrumView; scope: string; record?: string; followingLine?: boolean; extras?: (point: SpectrumPlotCursor | null) => MenuGroup;
    pointDetails?: PointDetailsTarget; detailDock?: HTMLElement | null;
    lineMenu?: (key: string) => MenuGroup[] | undefined; chooseMarker?: (key: string) => void }
  onPrint?: (range: SpectrumViewRange) => void
  printDisabledReason?: string
  toolbar?: import('react').ReactNode
  emptyText?: string
  emptyHeading?: string
  onPick?: (pointIndex: number | null) => void
  legacyTitle?: import('react').ReactNode
  focusPoint?: number | null
  focusRevision?: number
}

// 调用方用任务/CCD 作为 key。换谱带重置工具与锁定点，同一观察范围可沿用倍率。
export function SpectrumInspector({ points, wavelengths, label, pointOrigin = 1, markers = [], fitPlot = false, iconToolbar = false, classic = false, captureView = false, grayscale = false,
  physicalScale, bandNavigation, ccdNavigation, ccdIndex, onPrint, printDisabledReason, toolbar,
  emptyHeading, emptyText = '暂无可显示的谱图', onPick, legacyTitle, yAxisLabel, focusPoint, focusRevision, panOnStripOnly = false, context }: Props) {
  const full = useMemo<Range>(() => ({
    xMin: pointOrigin, xMax: Math.max(pointOrigin + 1, points.length - 1 + pointOrigin),
    yMin: Math.min(0, ...points), yMax: Math.max(1, ...points)
  }), [points, pointOrigin])
  const [initialRange, setInitialRange] = useState(() => {
    const saved = context?.fixed.lastRange.current
    if (!context || !saved) return null
    if (context.followingLine && context.record && saved.record === context.record) return { ...saved, follow: true }
    return context.fixed.enabled && saved.scope === context.scope ? { ...saved, follow: false } : null
  })
  const [range, setRange] = useState<Range | null>(null)
  const [captureZoom, setCaptureZoom] = useState<CaptureZoom | undefined>(initialRange?.capture)
  const menu = useContextMenu<{ point: SpectrumPlotCursor | null; marker?: string }>()
  const [tool, setTool] = useState<'crosshair' | 'pan' | 'box'>('crosshair')
  const [cursor, setCursor] = useState<SpectrumPlotCursor | null>(null)
  const [locked, setLocked] = useState(false)
  const [point, setPoint] = useState<number>(pointOrigin)
  useEffect(()=>()=>onPick?.(null),[onPick])
  const root = useRef<HTMLDivElement>(null)
  const observerDialog = useRef<HTMLDialogElement>(null)
  const [{ width, height, dpr }, setFrame] = useState({ width: 872, height: 0, dpr: 1 })
  const [screenPixels, setScreenPixels] = useState(screenPixelWidth)
  const currentScreenWidth = useContext(ScreenWidthContext)
  const [manualScale, setScale] = useState<CaptureScale | null>(initialRange?.follow ? initialRange.scale : null)
  const hasPoints = points.length > 0
  const ccdDisabled = !ccdNavigation?.indices.length || (classic && !hasPoints)
  const legacyPlot = Boolean(legacyTitle) && !captureView
  useLayoutEffect(() => {
    if (!iconToolbar || !root.current) return
    return observeSpectrumPlotFrame(root.current, (frame, dpr) => {
      setFrame(previous => previous.width === frame.width && previous.height === frame.height && previous.dpr === dpr
        ? previous : { width: frame.width, height: frame.height, dpr })
      setScreenPixels(screenPixelWidth())
    })
  }, [iconToolbar, hasPoints, legacyPlot, classic, captureView, grayscale])
  const physicalSpacing = 10 * physicalPointPixels(physicalScale?.pointWidthUm,
    currentScreenWidth ?? physicalScale?.screenWidthMm, screenPixels || physicalScale?.screenResolutionPx || 0)
  const capture = useMemo(() => captureView ? captureViewport(full, width, physicalSpacing / dpr, captureZoom) : null,
    [captureView, full, width, physicalSpacing, dpr, captureZoom])
  const scale = capture ? capture.state.scale : manualScale
  const spacing = scale === 10 ? physicalSpacing : scale ?? 1
  const manualView = range ?? (initialRange?.follow
    ? lineViewport(full, initialRange.zoom, (focusPoint ?? 0) + pointOrigin)
    : initialRange ? { ...full, xMin: initialRange.xMin, xMax: initialRange.xMax } : full)
  const view = capture?.range ?? limitSpectrumRange(scale && spacing > 0
    ? { ...manualView, xMax: manualView.xMin + width * dpr / spacing }
    : manualView, full)
  const zoomLevel = spectrumZoomLevels(view, full)
  const xZoom = capture?.controls.x ?? spectrumAxisZoomState(zoomLevel.x)
  const yZoom = capture?.controls.y ?? spectrumAxisZoomState(zoomLevel.y)
  const savedRange = context?.fixed.lastRange
  useLayoutEffect(() => {
    if (savedRange && hasPoints && context?.scope !== undefined && view.xMax > view.xMin) {
      savedRange.current = { scope: context.scope, xMin: view.xMin, xMax: view.xMax, capture: capture?.state,
        record: context.record, zoom: lineMagnification(view, full), scale: manualScale }
    }
  }, [savedRange, hasPoints, context?.scope, context?.record, view.xMin, view.xMax, view.yMin, view.yMax, full, capture, manualScale])
  const following = Boolean(context?.fixed.showDetails && context.pointDetails)
  const target = context?.pointDetails
  const follow = useSpectrumPointFollow(following && hasPoints, `${target?.recordId}:${target?.ccd}`,
    cursor?.datum.point.point_index ?? null, locked)
  const openSpectrumMenu = context ? (event: MouseEvent, picked: SpectrumPlotCursor | null, marker?: string) => {
    if (marker && context.lineMenu) context.chooseMarker?.(marker)
    menu.open(event, { point: picked, marker })
  } : undefined
  const curves = useMemo(() => [{ id: 'current', label, color: '#1570a6', priority: true,
    data: points.map((value, index) => ({ x: index + pointOrigin, y: value,
      point: { point_index: index, value, wavelength_nm: wavelengths?.[index] } })) }], [points, wavelengths, label, pointOrigin])
  const liveCursor = cursor && points[cursor.datum.point.point_index] !== undefined ? {
    ...cursor, datum: { ...cursor.datum, y: points[cursor.datum.point.point_index],
      point: { ...cursor.datum.point, value: points[cursor.datum.point.point_index],
        wavelength_nm: wavelengths?.[cursor.datum.point.point_index] } }
  } : null

  useEffect(() => {
    if (!hasPoints) { setCursor(null); setLocked(false); setRange(null); setScale(null); onPick?.(null) }
  }, [hasPoints, onPick])
  const reset = () => { setInitialRange(null); setScale(null); setRange(null); setCursor(null); setLocked(false); setPoint(pointOrigin); onPick?.(null) }
  const chooseScale = (next: CaptureScale | null) => {
    if (capture) return setCaptureZoom(capture.preset(next))
    setScale(next)
    setRange(next ? view : { ...view, xMin: full.xMin, xMax: full.xMax })
  }
  const fitWidth = () => chooseScale(null)
  const resetY = () => capture ? setCaptureZoom({ ...capture.state, yZoom: 1, yOffset: 0 })
    : setRange({ ...view, yMin: full.yMin, yMax: full.yMax })
  const zoom = (axis: SpectrumAxis, factor: number) => {
    if (capture) return setCaptureZoom(capture.step(axis, factor))
    if (axis === 'x') setScale(null)
    setRange(stepSpectrumRange(view, full, axis, factor))
  }
  const boxSelect = (next: Range, strip = false) => {
    if (capture) return setCaptureZoom(capture.select(next, strip, height))
    setScale(null)
    setRange(limitSpectrumRange(next, full))
    setTool('crosshair')
  }
  const pan = (x: number, y: number) => {
    if (capture) return setCaptureZoom(capture.pan(x, y))
    const dx = x * (view.xMax - view.xMin), dy = y * (view.yMax - view.yMin)
    setRange({ xMin: view.xMin - dx, xMax: view.xMax - dx, yMin: view.yMin + dy, yMax: view.yMax + dy })
  }
  const toggleLock = (picked: SpectrumPlotCursor | null = liveCursor) => {
    if (!picked) return
    const next = !locked
    setCursor(picked)
    setPoint(picked.datum.x)
    setLocked(next)
    onPick?.(next ? picked.datum.point.point_index : null)
  }
  const readPoint = (value: number) => {
    setPoint(value)
    const index = value - pointOrigin
    if (!Number.isInteger(index) || index < 0 || index >= points.length) return
    const datum = curves[0].data[index]
    setCursor({ curveId: 'current', curveLabel: label, x: 0, y: 0, datum, datumIndex: index })
    setLocked(true)
    setTool('crosshair')
    onPick?.(index)
  }
  useEffect(() => {
    if (!hasPoints) return
    if (focusPoint == null) {
      if (focusRevision) { setCursor(null); setLocked(false); onPick?.(null) }
      return
    }
    const index = Math.round(focusPoint)
    if (index < 0 || index >= points.length) return
    readPoint(index + pointOrigin)
    // Keep the detector scale stationary while the operator drags a peak.
    if (markers?.some(marker => marker.move) && index + pointOrigin >= view.xMin && index + pointOrigin <= view.xMax) return
    if (capture) return setCaptureZoom(capture.center(index + pointOrigin))
    const span = Math.min(full.xMax-full.xMin, view.xMax - view.xMin)
    const start = Math.max(full.xMin,Math.min(full.xMax-span,index+pointOrigin-span/2))
    setRange({ ...view, xMin: start, xMax: start + span })
  }, [focusPoint, focusRevision, hasPoints])
  const updateCursor = (next: SpectrumPlotCursor | null) => { setCursor(next); if (next) setPoint(next.datum.x) }
  const plot = <SpectrumPlot fitContainer={fitPlot} stretch={legacyPlot} captureView={captureView} curves={curves} xStart={view.xMin} xEnd={view.xMax} yStart={view.yMin} yEnd={view.yMax}
    tool={tool} cursor={liveCursor} locked={locked}
    onCursor={updateCursor} onToggleLock={toggleLock}
    onPointerPresence={target ? follow.plotPresence : undefined}
    onPan={(x, y) => { if (!panOnStripOnly) pan(x, y) }}
    onRevealX={capture ? x => setCaptureZoom(capture.center(x)) : undefined}
    onBoxSelect={boxSelect} onZoomY={factor => zoom('y', factor)} markers={markers} onSpectrumContext={openSpectrumMenu}
    wavelengthAxis={Boolean(wavelengths)} xAxisLabel={`CCD 点位 (${pointOrigin} 起)`} yAxisLabel={yAxisLabel??"强度 (ADC)"} />
  const readout = <div className="inspector-readout">
    <label>读取点位 <NumericInput min={pointOrigin} max={points.length - 1 + pointOrigin} step={1} value={point}
      onValueChange={readPoint} data-observation-input="true" onFocus={() => { setLocked(false); onPick?.(null) }} /></label>
    <output aria-label="谱图点位读数">{liveCursor
      ? `点位 ${liveCursor.datum.x} · 强度 ${displayIntensity(liveCursor.datum.y)}${locked ? ' · 已锁定' : ''}`
      : '移动鼠标查看强度，单击曲线锁定点位'}</output>
    <small>视野 {view.xMin.toFixed(1)}–{view.xMax.toFixed(1)} · 强度 {view.yMin.toFixed(1)}–{view.yMax.toFixed(1)}</small>
  </div>
  const surface = legacyTitle || grayscale ? <LegacySpectrumSurface title={legacyTitle} showReadout={!captureView} captureView={captureView}
    ccdIndex={ccdIndex} pointOrigin={pointOrigin}
    curves={curves} xMin={view.xMin} xMax={view.xMax} yMin={view.yMin} yMax={view.yMax}
    cursor={liveCursor} locked={locked} tool={tool} onCursor={updateCursor} onToggleLock={toggleLock}
    onPointerPresence={target ? follow.plotPresence : undefined}
    onPan={pan} onBox={next => boxSelect(next, true)} onSpectrumContext={openSpectrumMenu}>{plot}</LegacySpectrumSurface> : plot
  const lineMenu = menu.target?.data.marker && context?.lineMenu?.(menu.target.data.marker)
  return <div ref={root} className="spectrum-inspector" aria-label={label}>
    {menu.target && context && hasPoints && <ContextMenu target={menu.target} close={menu.close} label={lineMenu ? '谱线位置菜单' : '谱图菜单'}
      groups={lineMenu || spectrumMenuGroups(ccdNavigation, view, full, zoom,
        { label: '固定视图', checked: context.fixed.enabled, run: context.fixed.toggle }, [
          ...(context.pointDetails ? [{ label: '显示分时', checked: following, run: () => {
            if (!following) {
              const picked = locked ? liveCursor : menu.target?.data.point ?? liveCursor
              follow.openAt(picked?.datum.point.point_index ?? null)
              setCursor(picked)
            }
            context.fixed.setShowDetails(!following)
          } }] : []),
          ...(context.extras?.(menu.target.data.point) ?? [])
        ], capture?.controls)} />}
    {legacyPlot ? <ObservationToolbar disabled={!hasPoints} tool={tool} setTool={setTool} fit={fitWidth}
      navigation={<>
        <SpectroscopyToolButton icon="previous-band" label="上一谱带" disabled={!bandNavigation?.canPrevious} onClick={bandNavigation?.previous}/>
        <SpectroscopyToolButton icon="next-band" label="下一谱带" disabled={!bandNavigation?.canNext} onClick={bandNavigation?.next}/>
        <SpectroscopyToolButton icon="previous-ccd" label="上一 CCD" disabled={!hasPoints||!ccdNavigation||ccdNavigation.indices.indexOf(ccdNavigation.current)<=0}
          onClick={()=>ccdNavigation?.choose(ccdNavigation.indices[ccdNavigation.indices.indexOf(ccdNavigation.current)-1])}/>
        <SpectroscopyToolButton icon="next-ccd" label="下一 CCD" disabled={!hasPoints||!ccdNavigation||ccdNavigation.indices.indexOf(ccdNavigation.current)>=ccdNavigation.indices.length-1}
          onClick={()=>ccdNavigation?.choose(ccdNavigation.indices[ccdNavigation.indices.indexOf(ccdNavigation.current)+1])}/>
        <LegacyCcdPicker aria-label="选择CCD" value={ccdNavigation?.current??0} disabled={!hasPoints||!ccdNavigation?.indices.length}
          onChange={event=>ccdNavigation?.choose(Number(event.target.value))}>
          {ccdNavigation?.indices.map(ccd=><option key={ccd} value={ccd}>{ccdNavigation.labels?.[ccd] ?? `CCD ${ccd+1}`}</option>)}
        </LegacyCcdPicker>
      </>}
      scales={<>{([1,4,10] as const).map(value=><SpectroscopyToolButton key={value} icon={value===1?'scale-1':value===4?'scale-4':'scale-10'}
        label={value===1?'一线一点':value===4?'一线四点':'十倍 CCD'} disabled={!hasPoints||(value===10&&!(physicalSpacing>0))} aria-pressed={scale===value}
        onClick={()=>chooseScale(value)}/>)}</>}
      zoom={zoom} zoomLevel={zoomLevel} resetY={resetY}
      print={()=>onPrint?.(view)} printDisabledReason={printDisabledReason??(!onPrint?'当前谱图不支持打印':undefined)} /> : <div className={`inspector-tools${iconToolbar ? ' inspector-icon-tools' : ''}`} role="group" aria-label="谱图观察工具">
      {iconToolbar && bandNavigation && <div className="inspector-tool-modes" role="group" aria-label="谱带切换">
        <SpectroscopyToolButton icon="previous-band" label="上一谱带" disabled={!bandNavigation.canPrevious} onClick={bandNavigation.previous} />
        <SpectroscopyToolButton icon="next-band" label="下一谱带" disabled={!bandNavigation.canNext} onClick={bandNavigation.next} />
      </div>}
      {iconToolbar && ccdNavigation && <div className="inspector-tool-modes spectroscopy-ccd-tools" role="group" aria-label="CCD切换">
        <SpectroscopyToolButton icon="previous-ccd" label="上一 CCD"
          disabled={(classic && !hasPoints) || ccdNavigation.indices.indexOf(ccdNavigation.current) <= 0}
          onClick={() => ccdNavigation.choose(ccdNavigation.indices[ccdNavigation.indices.indexOf(ccdNavigation.current) - 1])} />
        <SpectroscopyToolButton icon="next-ccd" label="下一 CCD"
          disabled={(classic && !hasPoints) || ccdNavigation.indices.indexOf(ccdNavigation.current) < 0 || ccdNavigation.indices.indexOf(ccdNavigation.current) >= ccdNavigation.indices.length - 1}
          onClick={() => ccdNavigation.choose(ccdNavigation.indices[ccdNavigation.indices.indexOf(ccdNavigation.current) + 1])} />
        <label className={classic ? 'classic-ccd-picker' : 'spectroscopy-ccd-choice'} data-disabled={ccdDisabled || undefined} title="选择CCD">
          {classic ? <SpectroscopyIcon name="select-ccd" /> : <span aria-hidden="true">CCD</span>}
          {classic && <span aria-hidden="true" />}<select aria-label="选择CCD" title="选择CCD" value={ccdNavigation.current} disabled={ccdDisabled}
          onChange={event => ccdNavigation.choose(Number(event.target.value))}>
          {!ccdNavigation.indices.length && <option value={ccdNavigation.current}>等待采集</option>}
          {ccdNavigation.indices.map(ccd => <option key={ccd} value={ccd}>{ccdNavigation.labels?.[ccd] ?? (classic ? `CCD ${ccd + 1}` : ccd + 1)}</option>)}
        </select></label>
      </div>}
      {iconToolbar ? <div className="inspector-tool-modes" role="group" aria-label="谱图工具">
        {([['crosshair', '十字线', 'crosshair'], ['box', '区域放大', 'box-zoom'], ['pan', '滚动工具', 'pan']] as const).map(([value, name, icon]) => (
          <button key={value} type="button" className="secondary-button inspector-icon-button" disabled={!hasPoints}
            aria-label={name} title={name} aria-pressed={tool === value} onClick={() => setTool(value)}>
            <SpectroscopyIcon name={icon} />
          </button>
        ))}
      </div> : <label>工具 <select aria-label="谱图工具" value={tool} disabled={!hasPoints}
        onChange={(event) => setTool(event.target.value as typeof tool)}>
        <option value="crosshair">十字线</option><option value="pan">滚动工具</option><option value="box">区域放大</option>
      </select></label>}
      {iconToolbar && <div className="inspector-tool-modes" role="group" aria-label="显示比例">
        <SpectroscopyToolButton icon="fit" label="适合图像" disabled={!hasPoints} onClick={fitWidth} />
        {([1, 4, 10] as const).map(value => <SpectroscopyToolButton key={value} icon={value === 1 ? 'scale-1' : value === 4 ? 'scale-4' : 'scale-10'}
          label={value === 1 ? '一线一点' : value === 4 ? '一线四点' : '十倍 CCD'}
          aria-description={value === 10 && !(physicalSpacing > 0) ? '需要有效的屏幕宽度、分辨率和CCD点宽' : undefined}
          disabled={!hasPoints || (value === 10 && !(physicalSpacing > 0))} aria-pressed={scale === value}
          onClick={() => chooseScale(value)} />)}
      </div>}
      {([
        ['横向放大', 'zoom-x-in', () => zoom('x', ZOOM_IN), xZoom.canEnlarge],
        ['横向缩小', 'zoom-x-out', () => zoom('x', ZOOM_OUT), xZoom.canShrink],
        ['纵向放大', 'zoom-y-in', () => zoom('y', ZOOM_IN), yZoom.canEnlarge],
        ['纵向缩小', 'zoom-y-out', () => zoom('y', ZOOM_OUT), yZoom.canShrink],
        ['适合图像', 'fit', reset, true]
      ] satisfies [string, SpectroscopyIconName, () => void, boolean][]).filter(([name]) => !iconToolbar || name !== '适合图像').map(([name, icon, action, enabled]) => (
        <button key={name} type="button" className={`secondary-button${iconToolbar ? ' inspector-icon-button' : ''}`}
          disabled={!hasPoints || !enabled} aria-label={name} title={name} onClick={action}>
          {iconToolbar ? <SpectroscopyIcon name={icon} /> : name}
        </button>
      ))}
      {iconToolbar && <SpectroscopyToolButton icon="reset-y" label="纵向还原" disabled={!hasPoints || !yZoom.canShrink} onClick={resetY} />}
      {!classic && <button type="button" className={`secondary-button${iconToolbar ? ' inspector-icon-button' : ''}`} disabled={!liveCursor}
        aria-label={locked ? '解除锁定' : '锁定点位'} title={locked ? '解除锁定' : '锁定点位'} aria-pressed={locked} onClick={() => toggleLock()}>
        {iconToolbar ? <SpectroscopyIcon name="lock" /> : locked ? '解除锁定' : '锁定点位'}
      </button>}
      {iconToolbar && (onPrint || classic) && <SpectroscopyToolButton icon="print" label="打印谱图" aria-description={printDisabledReason}
        disabled={!hasPoints || !onPrint || Boolean(printDisabledReason)}
        onClick={() => onPrint?.({ ...view, xMax: Math.min(view.xMax, full.xMax) })} />}
      {toolbar}
    </div>}
    {hasPoints ? <>
      <div className="spectrum-point-layout">
        <div className="spectrum-point-plot">
          {classic ? <div className={`legacy-plot-frame${captureView ? ' capture-plot-frame' : ''}`} onDoubleClick={captureView ? undefined : () => observerDialog.current?.showModal()}>
            {captureView && <output className="capture-plot-readout" aria-label="谱图同步读数" title={liveCursor?.datum.y.toString()}>
              {liveCursor ? `强度：${displayIntensity(liveCursor.datum.y)}　${
                spectrumCoordinate(ccdIndex, liveCursor.datum.x, liveCursor.datum.point.wavelength_nm)}${locked ? ' · 已锁定' : ''}` : '强度：—　坐标：—'}
            </output>}{surface}</div> : surface}
        </div>
        {following && target && context && <SpectrumPointPanel dock={context.detailDock} target={target} follow={follow}
          onClose={() => context.fixed.setShowDetails(false)} />}
      </div>
      {!captureView && (classic ? <dialog ref={observerDialog} className="spectrum-observer-dialog" aria-label="谱图点位与视野">
        <header><h2>谱图点位与视野</h2><button type="button" aria-label="关闭谱图读数" onClick={() => observerDialog.current?.close()}>×</button></header>
        {readout}<button type="button" aria-label={locked ? '解除锁定' : '锁定点位'} disabled={!liveCursor} onClick={() => toggleLock()}>{locked ? '解除锁定' : '锁定点位'}</button>
      </dialog> : !legacyTitle && readout)}
      {!classic && !legacyTitle && markers.length > 0 && <div className="inspector-markers" aria-label="谱线位置">
        {markers.map((marker) => <button className={`secondary-button ${marker.kind}`} key={marker.key}
          title={marker.label} onClick={() => setRange({ ...full,
            xMin: Math.max(full.xMin, marker.position - 30), xMax: Math.min(full.xMax, marker.position + 30) })}>
          {marker.label}
        </button>)}
      </div>}
    </> : <div className="inspector-empty" title={emptyText}>
      {emptyHeading ? <SpectrumPlaceholder heading={emptyHeading}>{emptyText}</SpectrumPlaceholder>
        : classic ? <span className="legacy-empty-banner">[无谱带可显示]</span> : emptyText}
    </div>}
  </div>
}
