import { useContext, useId, useLayoutEffect, useMemo, useRef, useState, type PointerEvent, type ReactNode } from 'react'
import type { DeviceEvent, DeviceProfile } from '../../api'
import { LegacyCcdPicker } from '../../components/LegacyCcdPicker'
import { SpectroscopyToolButton } from '../../components/SpectroscopyToolButton'
import { observeCanvasEnvironment, plotX, plotY, renderSpectrumCanvas } from '../../components/canvasSpectrumRenderer'
import { clampSpectrumZoom, MAX_SPECTRUM_ZOOM, ZOOM_IN, ZOOM_OUT } from '../../components/spectrumZoom'
import { ContextMenu, useContextMenu } from '../../components/ContextMenu'
import { zoomMenuItems } from '../../components/spectrumMenu'
import { physicalPointPixels, screenPixelWidth, ScreenWidthContext } from '../../components/screenCalibration'
import { alignmentStats, alignmentXRange, alignmentYRange, initialAlignmentViews, resetAlignmentView, type AlignmentView } from './alignmentView'
import './alignment-monitor.css'

const EMPTY: number[] = []
const SURFACE = { left: 0, top: 0, width: 513, height: 128, viewWidth: 513, viewHeight: 128 }
const CURVE_RECT = { ...SURFACE, top: 1, width: 512, height: 126 }
const X_GRID = Array.from({ length: 9 }, (_, index) => index * 64)
const Y_GRID = [0, 63.5, 127]
type Props = {
  indices: number[]; frame: DeviceEvent | null; profile: DeviceProfile | undefined; active: boolean
  connection: ReactNode; footer: ReactNode; canFinish: boolean; finish: () => Promise<void>
  turnControl?: ReactNode
}

/** FmDebug: one shared toolbar acts on the focused one of three CCD views. */
export function AlignmentMonitor({ indices, frame, profile, active, connection, footer, canFinish, finish, turnControl }: Props) {
  const root = useRef<HTMLElement>(null)
  const clip = useId()
  const [views, setViews] = useState(() => initialAlignmentViews(indices))
  const [selected, setSelected] = useState(0)
  const current = views[selected]
  const menu = useContextMenu<number>()
  const [subtractBackground, setSubtractBackground] = useState(true)
  const [canvasEnvironment, setCanvasEnvironment] = useState(() => ({ plotWidth: 513, ratio: window.devicePixelRatio || 1, screenPixels: screenPixelWidth() }))
  const { plotWidth, ratio, screenPixels } = canvasEnvironment
  const currentScreenWidth = useContext(ScreenWidthContext)
  const [cursor, setCursor] = useState<{ slot: number; point: number } | null>(null)
  const [drag, setDrag] = useState<{ slot: number; x0: number; y0: number; x: number; y: number } | null>(null)
  const physicalPointPx = physicalPointPixels(profile?.point_width_um,
    currentScreenWidth ?? profile?.screen_width_mm, screenPixels || profile?.screen_resolution_px || 0)
  useLayoutEffect(() => {
    const element = root.current
    if (!element || !active) return
    const viewport = element.closest('.page-scroll-region')
    let frame = 0
    const resize = () => {
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(() => {
        const bottom = viewport?.getBoundingClientRect().bottom ?? window.innerHeight
        // Use its layout position; scrolling must not make the desk grow taller.
        element.style.height = `${Math.max(650, Math.floor(bottom - element.getBoundingClientRect().top - (viewport?.scrollTop ?? 0) - 8))}px`
      })
    }
    const observer = new ResizeObserver(resize)
    observer.observe(element)
    if (viewport) observer.observe(viewport)
    window.addEventListener('resize', resize); resize()
    return () => { cancelAnimationFrame(frame); observer.disconnect(); window.removeEventListener('resize', resize) }
  }, [active])
  useLayoutEffect(() => {
    const element = root.current
    if (!element) return
    const plots = element.querySelectorAll<SVGSVGElement>('.alignment-plot')
    const refresh = () => setCanvasEnvironment({
      plotWidth: plots[0].getBoundingClientRect().width || SURFACE.width,
      ratio: window.devicePixelRatio || 1,
      screenPixels: screenPixelWidth()
    })
    const resize = new ResizeObserver(refresh)
    plots.forEach(plot => resize.observe(plot))
    const stopObserving = observeCanvasEnvironment(refresh, element)
    refresh()
    return () => { resize.disconnect(); stopObserving() }
  }, [])
  const series = useMemo(() => views.map(view => {
    const points = frame?.ccds.find(ccd => ccd.ccd_index === view.ccd)?.points ?? EMPTY
    return { points, stats: alignmentStats(points), x: alignmentXRange(view, points.length, plotWidth, ratio, physicalPointPx, MAX_SPECTRUM_ZOOM),
      y: alignmentYRange(points, subtractBackground, view.zoomY) }
  }), [views, frame, plotWidth, ratio, physicalPointPx, subtractBackground])
  useLayoutEffect(() => {
    // Draw and clear in the same commit as the frame and its DOM state.
    root.current?.querySelectorAll<HTMLCanvasElement>('.alignment-canvas-layer').forEach(canvas => {
      const svg = canvas.nextElementSibling
      const ctx = canvas.getContext('2d')
      if (!svg || !ctx) return
      const { points, x, y } = series[Number(canvas.dataset.slot)]
      const { width, height } = svg.getBoundingClientRect()
      const styles = getComputedStyle(svg)
      const readVar = (token: string) => styles.getPropertyValue(token).trim()
      renderSpectrumCanvas(ctx, {
        rect: SURFACE, curveViewport: { rect: CURVE_RECT, clampTop: true },
        cssWidth: width, cssHeight: height, dpr: canvasEnvironment.ratio, preserveAspectRatio: 'none',
        xStart: x.min, xEnd: x.max, yStart: y.min, yEnd: y.max,
        xTicks: X_GRID, yTicks: Y_GRID, gridInViewBox: true, gridLineDash: [2, 3], gridLineWidth: 0.75,
        backgroundColor: 'var(--spec-plot)', gridColor: 'var(--spec-grid)', readVar,
        curves: points.length ? [{ data: points.map((value, index) => ({ x: index + 1, y: value })),
          color: 'var(--spec-primary-curve)', priority: false }] : [],
        lineWidth: Number.parseFloat(readVar('--spec-curve-width')) || 1.25, lineOpacity: 1
      })
      canvas.dataset.renderSeq = String(Number(canvas.dataset.renderSeq) + 1)
    })
  }, [series, canvasEnvironment])
  const peak = series.reduce<{ value: number; ccd: number; point: number } | null>((best, item, slot) =>
    item.stats && item.stats.max > 1000 && (!best || item.stats.max > best.value)
      ? { value: item.stats.max, ccd: views[slot].ccd!, point: item.stats.peakIndex + 1 } : best, null)
  const currentSeries = series[selected]
  const hasPoints = currentSeries.points.length > 0
  const update = (slot: number, patch: Partial<AlignmentView>) => setViews(values => values.map((value, index) => index === slot ? { ...value, ...patch } : value))
  const resetAll = () => { setViews(values => values.map(value => resetAlignmentView(value.ccd))); setCursor(null); setDrag(null) }
  const fit = (slot: number) => update(slot, { scale: null, span: null, start: 1 })
  const resetY = (slot: number) => update(slot, { zoomY: 1 })
  const zoomX = (slot: number, factor: number) => {
    const range = series[slot].x
    const span = Math.min(range.full, Math.max(range.minimum, range.span * factor))
    update(slot, { scale: null, span, start: (range.min + range.max - span) / 2 })
  }
  const zoomY = (slot: number, factor: number) => update(slot, { zoomY: clampSpectrumZoom(views[slot].zoomY / factor) })
  const selectCcd = (ccd: number) => {
    // FmDebug.SetActiveIen fixes the first view; PmSelCcd excludes displayed CCDs.
    if (selected === 0 || !indices.includes(ccd) || views.some((view, slot) => slot !== selected && view.ccd === ccd)) return
    setViews(values => values.map((value, slot) => slot === selected ? resetAlignmentView(ccd) : value))
    setCursor(null)
  }
  const position = (event: PointerEvent<SVGSVGElement>) => {
    const bounds = event.currentTarget.getBoundingClientRect()
    return { x: Math.max(0, Math.min(1, (event.clientX - bounds.left) / bounds.width)), y: Math.max(0, Math.min(1, (event.clientY - bounds.top) / bounds.height)) }
  }
  const atPoint = (slot: number, fraction: number) =>
    series[slot].x.min + Math.min(1, fraction * 513 / 512) * series[slot].x.span
  const move = (slot: number, event: PointerEvent<SVGSVGElement>) => {
    const point = position(event)
    if (drag?.slot === slot) { setDrag({ ...drag, ...point }); return }
    if (views[slot].tool !== 'crosshair' || !series[slot].points.length) return
    setCursor({ slot, point: Math.max(0, Math.min(series[slot].points.length - 1, Math.round(atPoint(slot, point.x)) - 1)) })
  }
  const endDrag = (slot: number, event: PointerEvent<SVGSVGElement>) => {
    if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId)
    if (drag?.slot === slot && Math.abs(drag.x - drag.x0) * plotWidth > 4) {
      const range = series[slot].x
      const span = Math.max(range.minimum, range.span * Math.abs(drag.x - drag.x0))
      update(slot, { scale: null, span, start: range.min + range.span * (drag.x + drag.x0) / 2 - span / 2,
        zoomY: clampSpectrumZoom(views[slot].zoomY / (1 - Math.min(drag.y, drag.y0))) })
    }
    setDrag(null)
  }
  const value = cursor ? series[cursor.slot]?.points[cursor.point] : undefined
  const menuSlot = menu.target?.data ?? selected
  const { x: menuRange, points: menuPoints } = series[menuSlot]
  const menuZoom = views[menuSlot].zoomY
  return <section ref={root} className="alignment-desk" aria-label="调试对中工作台">
    {menu.target && <ContextMenu target={menu.target} close={menu.close} label={`第 ${menuSlot + 1} 路对中曲线菜单`} groups={[
      [{ label: '适合图像', disabled: !menuPoints.length, run: () => fit(menuSlot) },
        ...zoomMenuItems('x', (_, factor) => zoomX(menuSlot, factor), Boolean(menuPoints.length && menuRange.span > menuRange.minimum), Boolean(menuPoints.length && menuRange.span < menuRange.full))],
      [...zoomMenuItems('y', (_, factor) => zoomY(menuSlot, factor), Boolean(menuPoints.length && menuZoom < MAX_SPECTRUM_ZOOM), Boolean(menuPoints.length && menuZoom > 1)),
        { label: '纵向还原', disabled: !menuPoints.length || menuZoom <= 1, run: () => resetY(menuSlot) }],
      [{ label: '全部还原', run: resetAll }]
    ]} />}
    <div className="alignment-connection-bar">{connection}</div>
    <div className="alignment-tools" role="toolbar" aria-label="调试对中查看工具">
      {turnControl && <>{turnControl}<span className="alignment-tool-separator" /></>}
      <label className="alignment-background"><input type="checkbox" checked={subtractBackground} onChange={event => setSubtractBackground(event.target.checked)} />扣除背景</label>
      <LegacyCcdPicker aria-label="设定 CCD" aria-description={selected === 0 ? '第一视图区的 CCD 固定' : undefined} value={current.ccd ?? ''}
        disabled={selected === 0 || !indices.length} onChange={event => selectCcd(Number(event.target.value))}>
        {current.ccd === null && <option value="">未安装 CCD</option>}
        {indices.map(index => <option key={index} value={index} disabled={views.some((view, slot) => slot !== selected && view.ccd === index)}>CCD {index + 1}</option>)}
      </LegacyCcdPicker>
      <span className="alignment-tool-separator" />
      <SpectroscopyToolButton icon="crosshair" label="查看工具" disabled={!hasPoints} aria-pressed={current.tool === 'crosshair'} onClick={() => update(selected, { tool: 'crosshair' })} />
      <SpectroscopyToolButton icon="box-zoom" label="区域放大" disabled={!hasPoints} aria-pressed={current.tool === 'box'} onClick={() => { update(selected, { tool: 'box' }); setCursor(null) }} />
      <span className="alignment-tool-separator" />
      <SpectroscopyToolButton icon="fit" label="适合图像" disabled={!hasPoints} onClick={() => fit(selected)} />
      {([1, 4, 10] as const).map(scale => <SpectroscopyToolButton key={scale} icon={`scale-${scale}`} label={scale === 1 ? '一线一点' : scale === 4 ? '一线四点' : '十倍 CCD'}
        aria-description={scale === 10 && !physicalPointPx ? '需要有效的 CCD 点宽与屏幕参数' : undefined} disabled={!hasPoints || (scale === 10 && !physicalPointPx)}
        aria-pressed={current.scale === scale} onClick={() => update(selected, { scale, start: 1 })} />)}
      <SpectroscopyToolButton icon="zoom-x-in" label="横向放大" disabled={!hasPoints || currentSeries.x.span <= currentSeries.x.minimum} onClick={() => zoomX(selected, ZOOM_IN)} />
      <SpectroscopyToolButton icon="zoom-x-out" label="横向缩小" disabled={!hasPoints || currentSeries.x.span >= currentSeries.x.full} onClick={() => zoomX(selected, ZOOM_OUT)} />
      <span className="alignment-tool-separator" />
      <SpectroscopyToolButton icon="zoom-y-in" label="纵向放大" disabled={!hasPoints || current.zoomY >= MAX_SPECTRUM_ZOOM} onClick={() => zoomY(selected, ZOOM_IN)} />
      <SpectroscopyToolButton icon="zoom-y-out" label="纵向缩小" disabled={!hasPoints || current.zoomY <= 1} onClick={() => zoomY(selected, ZOOM_OUT)} />
      <SpectroscopyToolButton icon="reset-y" label="纵向还原" disabled={!hasPoints || current.zoomY <= 1} onClick={() => resetY(selected)} />
      <span className="alignment-tool-separator" />
      <SpectroscopyToolButton icon="fit" label="还原全部 CCD 视图" onClick={resetAll} />
      <SpectroscopyToolButton icon="close" label="结束调试" disabled={!canFinish} onClick={() => void finish()} />
    </div>
    <div className="alignment-canvas">
      <output className="alignment-peak" data-has-peak={Boolean(peak)} aria-label="最大峰值">{peak ? `最大峰值强度:${peak.value} 位置:(${peak.ccd + 1}, ${peak.point})` : '未发现有效峰值'}</output>
      <output className="alignment-point" aria-label="当前点位读数">{cursor && value !== undefined
        ? <>强度:<strong>{value}</strong>　位置:({views[cursor.slot].ccd! + 1}, {cursor.point + 1})</> : '移动鼠标查看点位强度；单击曲线选择活动视图区'}</output>
      <div className="alignment-plots">{views.map((view, slot) => {
        const { points, x, y } = series[slot]
        const toX = (point: number) => plotX(point, x.min, x.max, CURVE_RECT)
        const toY = (value: number) => Math.max(CURVE_RECT.top, plotY(value, y.min, y.max, CURVE_RECT))
        const picked = cursor?.slot === slot && value !== undefined ? cursor.point : null
        return <div key={slot} className={`alignment-row ${selected === slot ? 'active' : ''}`} data-testid={`alignment-view-${slot}`} data-ccd={view.ccd ?? ''}
          data-y-min={y.min} data-y-max={y.max} data-x-min={x.min} data-x-max={x.max} data-zoom-y={view.zoomY}>
          <div className="alignment-axis-labels"><span>{points.length ? Math.round(y.max) : '--'}</span>
            <button className="alignment-select-view" aria-label={`选择视图区 ${slot + 1}`} aria-pressed={selected === slot} onClick={() => setSelected(slot)}>{view.ccd === null ? '未安装' : `CCD${view.ccd + 1}`}</button>
            <span>{points.length ? y.min : '--'}</span></div>
          <div className="alignment-plot-column">
            <div className="alignment-plot-surface">
            <canvas className="alignment-canvas-layer" aria-hidden="true" data-slot={slot} data-point-count={String(points.length)} data-ccd={view.ccd === null ? '' : String(view.ccd)}
              data-x-min={x.min} data-x-max={x.max} data-y-min={y.min} data-y-max={y.max} data-render-seq="0" />
            <svg className="alignment-plot" role="img" aria-label={`视图区 ${slot + 1} CCD ${view.ccd === null ? '未安装' : view.ccd + 1} 实时曲线`} viewBox="0 0 513 128" preserveAspectRatio="none" tabIndex={0}
               onFocus={() => setSelected(slot)} onContextMenu={event => { setSelected(slot); menu.open(event, slot) }} onPointerDown={event => {
                 if (event.button !== 0) return
                setSelected(slot); event.currentTarget.focus()
                if (view.tool === 'box' && points.length) { const point = position(event); event.currentTarget.setPointerCapture(event.pointerId); setDrag({ slot, x0: point.x, y0: point.y, ...point }) }
              }} onPointerMove={event => move(slot, event)} onPointerUp={event => endDrag(slot, event)} onPointerCancel={() => setDrag(null)}
              onPointerLeave={() => { if (!drag) setCursor(null) }} onKeyDown={event => {
                if (!points.length || !['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key) || event.altKey || event.ctrlKey || event.shiftKey || event.metaKey) return
                event.preventDefault()
                if (event.key === 'ArrowUp' || event.key === 'ArrowDown') zoomY(slot, event.key === 'ArrowUp' ? ZOOM_IN : ZOOM_OUT)
                else {
                  const step = event.key === 'ArrowRight' ? 1 : -1
                  const point = Math.max(0, Math.min(points.length - 1, (picked ?? Math.ceil(x.min) - 1) + step))
                  const position = point + 1
                  setCursor({ slot, point })
                  if (position < x.min) update(slot, { start: position })
                  else if (position > x.max) update(slot, { start: position - x.span })
                }
              }}>
              <defs><clipPath id={`${clip}-${slot}`}><rect width="513" height="128"/></clipPath></defs>
              <rect className="alignment-plot-background" width="513" height="128"/>
              <g clipPath={`url(#${clip}-${slot})`}>
                {picked !== null && <g className="alignment-crosshair"><line x1={toX(picked + 1)} x2={toX(picked + 1)} y1="0" y2="128"/><line x1="0" x2="513" y1={toY(points[picked])} y2={toY(points[picked])}/></g>}
                {drag?.slot === slot && <rect className="alignment-selection" x={Math.min(drag.x, drag.x0) * 513} y={Math.min(drag.y, drag.y0) * 128} width={Math.abs(drag.x - drag.x0) * 513} height={Math.abs(drag.y - drag.y0) * 128}/>}</g>
            </svg>
            {!points.length && <span className="alignment-empty">{view.ccd === null ? '未安装 CCD' : '等待调试数据'}</span>}
            </div>
            <div className="alignment-x-range"><span>{Math.ceil(x.min)}</span><span>{points.length ? Math.floor(x.max) : '--'}</span></div>
          </div>
        </div>
      })}</div>
    </div>
    <footer className="alignment-status" role="status">{footer}</footer>
  </section>
}
