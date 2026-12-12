import { useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { api, type SpectrumRecord, type SpectrumRecordSummary } from '../../api'
import { observeSpectrumPlotFrame, type SpectrumPlotCurve } from '../../components/SpectrumPlot'
import { physicalPointPixels, screenPixelWidth, ScreenWidthContext } from '../../components/screenCalibration'
import { clampSpectrumZoom, limitSpectrumRange, stepSpectrumRange, type SpectrumAxis, type SpectrumViewRange } from '../../components/spectrumZoom'
import type { SpectrumViewerSnapshot } from '../../stores/workbenchStore'

const palette = ['#1c68b2', '#c75b39', '#27805d', '#8b5bb5', '#d18b22', '#247c8b', '#b54769', '#58677a']

type ViewportState = Pick<SpectrumViewerSnapshot, 'manualZoomX' | 'zoomY' | 'panX' | 'panY' | 'tool' | 'pixelMode' | 'pointCoordinates'>

type ViewportOptions = {
  token: string
  active: SpectrumRecord | null
  raw: boolean
  multiView: boolean
  selectedId: string | null
  displayIds: string[]
  details: Record<string, SpectrumRecord>
  records: SpectrumRecordSummary[]
  priorityId: string | null
  mode: SpectrumViewerSnapshot['mode']
  frameVisible: boolean
  referenceShift: number
  clearCursor: () => void
  onToast: (message: string) => void
}

export function useSpectrumViewport({
  token, active, raw, multiView, selectedId, displayIds, details, records, priorityId, mode,
  frameVisible, referenceShift, clearCursor, onToast,
}: ViewportOptions) {
  const [manualZoomX, setZoomX] = useState(1)
  const [zoomY, setZoomY] = useState(1)
  const [panX, setPanX] = useState(0)
  const [panY, setPanY] = useState(0)
  const [tool, setTool] = useState<'crosshair' | 'pan' | 'box'>('crosshair')
  const [pixelMode, setPixelMode] = useState<1 | 4 | 10 | null>(null)
  const [usePixelScale, setPointCoordinates] = useState(false)
  const legacyAxis = active?.kind === 'raw' && ['cdt', 'cmt', 'edt'].includes(active.format)
  const pointCoordinates = legacyAxis || usePixelScale
  const plotRef = useRef<HTMLDivElement>(null)
  const [plotPixels, setPlotPixels] = useState(872)
  const [screenPixels, setScreenPixels] = useState(screenPixelWidth)
  const currentScreenWidth = useContext(ScreenWidthContext)
  const [screenProfiles, setScreenProfiles] = useState<Awaited<ReturnType<typeof api.spectrumDisplayProfiles>>>([])
  const [screenProfileId, setScreenProfileId] = useState(0)

  useEffect(() => {
    let live = true
    void api.spectrumDisplayProfiles(token).then(profiles => {
      if (!live) return
      setScreenProfiles(profiles)
      setScreenProfileId(profiles[0]?.id ?? 0)
    }).catch(() => {})
    return () => { live = false }
  }, [token])
  useEffect(() => {
    if (multiView) setTool(current => current === 'pan' ? 'crosshair' : current)
  }, [multiView])

  const curves = useMemo<SpectrumPlotCurve[]>(
    () =>
      displayIds.filter(id => !frameVisible || id === selectedId).flatMap((id, index) => {
        const record = details[id]
        if (!record) return []
        const points =
          id === selectedId && frameVisible
            ? (record.frame_detail?.ccd.points ?? record.ccd?.points ?? [])
            : record.kind !== 'result'
              ? (record.ccd?.points ?? [])
              : (record.line?.points ?? [])
        const data = points
          .map((point, pointIndex) => {
            const x = pointCoordinates && record.kind !== 'result' ? Number(point.point_index ?? pointIndex) + (legacyAxis ? 1 : 0) :
              Number(point.wavelength_nm ?? point.step ?? point.x ?? pointIndex) +
              (record.kind !== 'result' ? referenceShift : 0)
            const y = Number(
              mode === 'peak'
                ? point.peak
                : mode === 'back'
                  ? point.back
                  : (point.value ?? point.peak ?? point.adc ?? 0)
            )
            return { point, x, y }
          })
          .filter((item) => Number.isFinite(item.x) && Number.isFinite(item.y))
        const summary = records.find((item) => item.id === id)
        return [
          {
            id,
            label: summary?.sample_name || summary?.band_name || id,
            color: palette[index % palette.length],
            priority: (priorityId ?? selectedId) === id,
            data
          }
        ]
      }),
    [displayIds, details, selectedId, frameVisible, referenceShift, mode, records, priorityId, pointCoordinates, legacyAxis]
  )

  useLayoutEffect(() => {
    if (!plotRef.current) return
    return observeSpectrumPlotFrame(plotRef.current, (frame, dpr) => {
      setPlotPixels(frame.width * dpr)
      setScreenPixels(screenPixelWidth())
    })
  }, [active?.id])
  const fullRange = useMemo(() => {
    const all = curves.flatMap((curve) => curve.data)
    if (!all.length) return { xMin: 0, xMax: 1, yMin: 0, yMax: 1 }
    const xs = all.map((item) => item.x)
    const ys = all.map((item) => item.y)
    const xMin = Math.min(...xs)
    const xMax = Math.max(...xs)
    const rawYMin = Math.min(...ys)
    const rawYMax = Math.max(...ys)
    if (legacyAxis) return { xMin, xMax: Math.max(xMax, xMin + 1), yMin: Math.min(0, rawYMin), yMax: Math.max(1, rawYMax) }
    const yPad = Math.max((rawYMax - rawYMin) * 0.08, 1)
    return { xMin, xMax: xMax === xMin ? xMin + 1 : xMax, yMin: rawYMin - yPad, yMax: rawYMax + yPad }
  }, [curves, legacyAxis])
  const fullXSpan = fullRange.xMax - fullRange.xMin
  const fullYSpan = fullRange.yMax - fullRange.yMin
  const profile = screenProfiles.find(p => p.id === screenProfileId)
  const screenWidth = screenProfileId === 0 ? currentScreenWidth ?? profile?.screen_width_mm : profile?.screen_width_mm
  const horizontalPixels = screenProfileId === 0 ? screenPixels || profile?.screen_resolution_px : profile?.screen_resolution_px
  const pointWidth = Number(active?.layout?.point_width_um ?? active?.layout?.point_width ?? 0)
  const physicalSpacing = 10 * physicalPointPixels(pointWidth, screenWidth, horizontalPixels ?? 0)
  const spacing = pixelMode === 10 ? physicalSpacing : pixelMode ?? 0
  const zoomX = raw && spacing > 0 ? clampSpectrumZoom(fullXSpan * spacing / Math.max(1, plotPixels)) : manualZoomX
  const xSpan = fullXSpan / zoomX
  const ySpan = fullYSpan / zoomY
  const xStart = fullRange.xMin + ((panX + 1) / 2) * Math.max(0, fullXSpan - xSpan)
  const xEnd = xStart + xSpan
  const yStart = fullRange.yMin + ((panY + 1) / 2) * Math.max(0, fullYSpan - ySpan)
  const yEnd = yStart + ySpan
  const view = { xMin: xStart, xMax: xEnd, yMin: yStart, yMax: yEnd }

  const setAxisRange = (axis: SpectrumAxis, next: SpectrumViewRange) => {
    const isX = axis === 'x'
    const fullSpan = isX ? fullXSpan : fullYSpan
    const start = isX ? next.xMin : next.yMin
    const end = isX ? next.xMax : next.yMax
    const zoom = clampSpectrumZoom(fullSpan / (end - start))
    const room = fullSpan - fullSpan / zoom
    const pan = room > 0 ? Math.max(-1, Math.min(1, 2 * (start - (isX ? fullRange.xMin : fullRange.yMin)) / room - 1)) : 0
    if (isX) {
      setPixelMode(null)
      setZoomX(zoom)
      setPanX(pan)
    } else {
      setZoomY(zoom)
      setPanY(pan)
    }
  }
  const zoomView = (axis: SpectrumAxis, factor: number) => setAxisRange(axis, stepSpectrumRange(view, fullRange, axis, factor))

  const viewState = useMemo<ViewportState>(
    () => ({ manualZoomX, zoomY, panX, panY, tool, pixelMode, pointCoordinates }),
    [manualZoomX, zoomY, panX, panY, tool, pixelMode, pointCoordinates],
  )
  const restoreViewport = (snapshot: ViewportState) => {
    setPointCoordinates(snapshot.pointCoordinates)
    const scale = snapshot.pixelMode
    setPixelMode(raw && (scale === 1 || scale === 4 || scale === 10) ? scale : null)
    setZoomX(snapshot.manualZoomX)
    setPanX(snapshot.panX)
    setZoomY(snapshot.zoomY)
    setPanY(snapshot.panY)
    setTool(multiView && snapshot.tool === 'pan' ? 'crosshair' : snapshot.tool)
  }
  const resetX = () => {
    setPixelMode(null)
    setPointCoordinates(false)
    setZoomX(1)
    setPanX(0)
  }
  const resetY = () => {
    setZoomY(1)
    setPanY(0)
  }
  const pan = (dx: number, dy: number) => {
    setPanX(value => Math.max(-1, Math.min(1, value - dx * 2)))
    setPanY(value => Math.max(-1, Math.min(1, value + dy * 2)))
  }
  const boxSelect = (range: SpectrumViewRange) => {
    const next = limitSpectrumRange(range, fullRange)
    setAxisRange('x', next)
    setAxisRange('y', next)
    setTool('crosshair')
  }
  const nativeX = (x: number) => {
    if (!pointCoordinates || !raw) return x
    const data = curves.find(curve => curve.id === selectedId)?.data ?? []
    if (!data.length) return x
    const index = x - data[0].x
    const lo=data[Math.max(0,Math.min(data.length-1,Math.floor(index)))]
    const hi=data[Math.max(0,Math.min(data.length-1,Math.ceil(index)))]
    const value=(item: typeof lo) => Number(item.point.wavelength_nm ?? item.point.step ?? item.point.point_index ?? item.x)+referenceShift
    return value(lo)+(value(hi)-value(lo))*(index-Math.floor(index))
  }
  const pixelScale = (mode: 1 | 4 | 10) => {
    if (!raw) return
    if (mode === 10 && !physicalSpacing)
      return onToast('十倍 CCD 需要有效的屏幕宽度和 CCD 点宽')
    setPointCoordinates(true)
    setPixelMode(mode)
    setPanX(0)
    clearCursor()
  }

  return {
    curves, plotRef, view, fullRange, fullXSpan, xSpan, viewState, zoomX, pixelMode, pointCoordinates, tool, setTool,
    restoreViewport, setAxisRange, zoomView, resetX, resetY, pan, boxSelect, nativeX, pixelScale,
    screenProfiles: screenProfiles.map(profile => profile.id === 0 ? { ...profile,
      screen_width_mm: currentScreenWidth ?? profile.screen_width_mm,
      screen_resolution_px: screenPixels || profile.screen_resolution_px,
    } : profile), screenProfileId, setScreenProfileId,
  }
}
