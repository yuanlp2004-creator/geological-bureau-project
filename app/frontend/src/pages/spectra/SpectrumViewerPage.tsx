import { OpenLegacyFile } from '../../components/OpenLegacyFile'
import { CompensationNotice } from '../../components/SampleCompensation'
import { sampleNumberLabel } from '../../components/sampleNumberLabel'
import type { CmtPreview } from '../../api/cmtOpening'
import { CmtOpeningPreview } from './CmtOpeningPreview'
import { PageFileActions } from '../../components/PageFileActions'
import { Download, RefreshCw } from 'lucide-react'
import { SpectrumPlaceholder } from '../../components/SpectrumPlaceholder'
import { memo, type ReactNode, useEffect, useEffectEvent, useLayoutEffect, useRef, useState } from 'react'
import { useButtonShortcuts } from '../../components/useButtonShortcuts'
import { api, type SpectrumRecord, type SpectrumRecordSummary } from '../../api'
import { ExposureIntervalInput } from '../../components/ExposureIntervalInput'
import { SpectrumPlot, type SpectrumPlotCursor, type SpectrumPlotCurve, type SpectrumContextHandler } from '../../components/SpectrumPlot'
import { ContextMenu, useContextMenu, type MenuGroup } from '../../components/ContextMenu'
import { spectralLineMenuGroups, spectrumMenuGroups } from '../../components/spectrumMenu'
import { SpectrumRecordList } from './SpectrumRecordList'
import { SpectrumViewToolbar } from './SpectrumViewToolbar'
import { SpectrumPointPanel, useSpectrumPointFollow } from '../../components/SpectrumPointPanel'
import { LegacyViewingDesk } from '../../components/LegacyViewingDesk'
import { LegacySpectrumSurface } from '../../components/LegacySpectrumSurface'
import { SpectroscopyToolButton } from '../../components/SpectroscopyToolButton'
import type { SpectrumCalibrationPosition } from '../../api/spectrumViewer'
import { SpectrumSampleNumbersDialog } from '../../components/SpectrumSampleNumbersDialog'
import type { SpectralLine } from '../../api/methods'
import { parseCcdCoordinate } from '../../components/legacyObservation'
import { ViewerDialog } from './ViewerDialog'
import { limitSpectrumRange } from '../../components/spectrumZoom'
import { displayLines } from '../../components/spectrumLineOrder'
import { validWave } from '../../components/spectrumCoordinates'
import { buildWorkbenchScopeKey } from '../../stores/workbenchStore'
import { groupKey } from './spectrumCatalog'
import { useSpectrumCatalog } from './useSpectrumCatalog'
import { useSpectrumDetails } from './useSpectrumDetails'
import { SpectrumMultiTable } from './SpectrumMultiTable'
import { SpectrumFileDialog, SpectrumPrintDialog, type SpectrumPrintSettings } from './SpectrumDialogs'
import { useSpectrumRequest } from './useSpectrumRequest'
import { useSpectrumOutput } from './useSpectrumOutput'
import { useSpectrumViewport } from './useSpectrumViewport'

type ViewerProps = {
  token: string; onToast: (message: string) => void; onClose?: () => void; actionsTarget?: HTMLElement | null
  viewing?: 'spectra' | 'evaporation'; initialFileGroup?: string; initialRecordId?: string; canExport?: boolean
  userId?: number; permissionsKey?: string; currentMethodVersionId?: number | null; canNumberSamples?: boolean; canUseSampleFiles?: boolean
}

type ViewerOperation = 'files' | 'print' | 'numbering' | 'clear-numbering'

// Keep the complete previous frame, including its original caption, inert until
// the next set of curves is available. No old data enters the new selection.
const SpectrumFrame = memo(({ children }: { switching: boolean; children: ReactNode }) => children,
  (_, next) => next.switching)

export function SpectrumViewerPage(props: ViewerProps) {
  const scopeKey = props.userId === undefined ? null : buildWorkbenchScopeKey({
    userId: props.userId, permissionsKey: props.permissionsKey ?? '',
    page: props.viewing ?? 'spectra', methodVersionId: props.currentMethodVersionId
  })
  return <SpectrumViewer key={JSON.stringify([scopeKey, props.initialFileGroup, props.initialRecordId])} {...props} scopeKey={scopeKey} />
}

function SpectrumViewer({ token, onToast, onClose, actionsTarget, viewing = 'spectra', initialFileGroup = '', initialRecordId,
  canExport = false, canNumberSamples = false, canUseSampleFiles = false, currentMethodVersionId, userId, scopeKey }: ViewerProps & { scopeKey: string | null }) {
  const catalog = useSpectrumCatalog({ token, viewing, scopeKey, userId, initialFileGroup, initialRecordId, onToast })
  const { selection, dispatch, hasExplicitTarget, ready: hasSettledList, busy: listBusy, revision: listRevision,
    records: visibleRecords, selected, filePicker } = catalog
  const { currentGroup, filters: { sourceKind, search, angleFilter } } = filePicker
  const { restoreApplied, isSessionCurrent, cancelRestore, takeViewport, persist } = catalog.restoration
  const { selectedId, priorityId, overlayIds, multiMode, rangeSelection, showRecords, recordLocked,
    ccd, line, mode, exposureStart, exposureEnd } = selection
  const setCcd = (ccd: number) => dispatch({ type: 'band', ccd })
  const [dialog,setDialog]=useState<{ name: ViewerOperation; owner: string | null } | null>(null)
  const [methodLines,setMethodLines]=useState<SpectralLine[]>([])
  const [loadedMethodVersionId, setLoadedMethodVersionId] = useState<number>()
  const [acknowledgedNotice, setAcknowledgedNotice] = useState('')
  const [openedByOperator, setOpenedByOperator] = useState(hasExplicitTarget)
  const [viewLine,setViewLine]=useState('')
  const [calibrations, setCalibrations] = useState<Record<string, {
    shift?: number; positions: Record<string, SpectrumCalibrationPosition>
  }>>({})
  const [calibrating, setCalibrating] = useState(false)
  const [cursor, setCursor] = useState<SpectrumPlotCursor | null>(null)
  const [locked, setLocked] = useState(false)
  const [locateValue, setLocateValue] = useState('')
  const pendingCoordinate = useRef<{ recordId: string; ccd: number; point: number; lineId?: string } | null>(null)
  const pendingLine = useRef<{ recordId: string; lineId: string } | null>(null)
  const [followPoint, setFollowPoint] = useState(viewing === 'evaporation')
  const [fixedView, setFixedView] = useState(true)
  const [priorityLine, setPriorityLine] = useState(true)
  const menu = useContextMenu<{ owner: string; point: SpectrumPlotCursor | null; marker?: string }>()
  const fileMenu = useContextMenu<null>()
  const [openingFile, setOpeningFile] = useState(false)
  const [preview, setPreview] = useState<CmtPreview | null>(null)
  const multiTableScroll = useRef(0)
  const referencedMethod = currentMethodVersionId ?? loadedMethodVersionId
  const rawReference = Object.values(calibrations[`${selectedId}:`]?.positions ?? {}).find(position => position.reference)
  const methodVersionId = selected?.kind === 'raw' && selected.format !== 'wdt' ? referencedMethod : undefined
  const referencePointDelta = methodVersionId ? -(rawReference?.offset_points ?? 0) : 0
  const { query: detailQuery, ready: hasSettledDetail, busy: detailBusy, error: detailError, reload: loadDetails,
    active, details, displayIds, selectedBand, raw, storageMode, exposureEnabled, switching,
  } = useSpectrumDetails(token, catalog, methodVersionId, referencePointDelta, onToast)
  const { begin: beginCalibration, invalidate: invalidateCalibration } = useSpectrumRequest(detailQuery, isSessionCurrent)
  useLayoutEffect(() => {
    setCursor(null)
    setLocked(false)
  }, [detailQuery])
  useEffect(() => {
    if (!catalog.restoration.hasPendingViewport(selectedId)) setViewLine('')
  }, [selectedId, angleFilter])

  const sampleView = viewing === 'spectra' && (selected?.format === 'cdt' || selected?.format === 'cmt' || selected?.task_kind === 'sample')
  const isFullTimeSample = selected?.format === 'cmt' || (selected?.task_kind === 'sample' && storageMode === 'full_interval')
  const multiView = sampleView && (multiMode === 'multi' || (multiMode === 'auto' && (selected?.format === 'cdt' || isFullTimeSample)))
  const isDispersion = selected?.format === 'wdt' || selected?.format === 'dispersion'
  const showExposure = raw && (isFullTimeSample || (!multiView && !sampleView))
  useEffect(()=>{
    setMethodLines([]);setLoadedMethodVersionId(undefined);setViewLine('')
    if(!selected||selected.kind==='sample'||currentMethodVersionId==null)return
    let cancelled=false
    void api.currentMethod(token).then(current=>{if(!cancelled){setMethodLines(current.referenced_version?.lines??[]);setLoadedMethodVersionId(current.referenced_version?.id)}}).catch(()=>{})
    return ()=>{cancelled=true}
  },[token,selected?.kind,currentMethodVersionId])
  const maxExposure = Math.max(1, Number(active?.ignition?.burn_count ?? selected?.burn_count ?? 1))
  const outputKey = JSON.stringify([detailQuery, canExport, mode])
  const { busy: outputBusy, save: saveOutput } = useSpectrumOutput(outputKey, isSessionCurrent, onToast)
  const busy = listBusy || detailBusy || openingFile || outputBusy
  // Keep the first curve through the catalog/detail handoff. It never enters
  // the selection, method, numbering, export or workspace restoration state.
  useLayoutEffect(() => { if (!busy) setPreview(null) }, [busy])
  useLayoutEffect(() => { setPreview(null) }, [token])
  const sampleNumberingEnabled = Boolean(canNumberSamples && currentGroup && active && !busy && (
    selected?.format === 'cdt' || selected?.format === 'cmt' || selected?.task_kind === 'sample'
  ))
  const viewOwner = detailQuery
  const operation = dialog && (dialog.owner === null || dialog.owner === detailQuery) ? dialog.name : null
  const setOperation = (name: ViewerOperation) => setDialog({ name, owner: name === 'files' ? null : detailQuery })
  const closeOperation = () => setDialog(current => current === dialog ? null : current)
  useLayoutEffect(() => {
    setDialog(current => current?.owner != null && current.owner !== detailQuery ? null : current)
  }, [detailQuery])
  useLayoutEffect(() => { menu.close() }, [viewOwner, menu.close])
  const turnIndices = active?.layout?.band_turn_indices as Array<number | null> | undefined
  const calibrationKey = `${selectedId}:${turnIndices?.[ccd] ?? ''}`
  const calibration = calibrations[calibrationKey]
  const referenceShift = methodVersionId ? 0 : calibration?.shift ?? 0
  const noticeKey = JSON.stringify([currentGroup, methodVersionId, active?.method_notice])

  useLayoutEffect(() => {
    setCalibrations({})
  }, [selectedId, token, methodVersionId])
  useLayoutEffect(() => { setCalibrating(false) }, [detailQuery])

  const clearCursor = () => {
    setCursor(null)
    setLocked(false)
  }
  const {
    curves, plotRef, view, fullRange, fullXSpan, xSpan, viewState, zoomX, pixelMode, pointCoordinates, tool, setTool,
    restoreViewport, setAxisRange, zoomView, resetX, resetY, pan, boxSelect, nativeX, pixelScale,
    screenProfiles, screenProfileId, setScreenProfileId,
  } = useSpectrumViewport({
    token, active, raw, multiView, selectedId, displayIds, details, records: visibleRecords, priorityId, mode,
    referenceShift, clearCursor, onToast,
  })
  const { xMin: xStart, xMax: xEnd, yMin: yStart, yMax: yEnd } = view

  const previousView = useRef<{ id: string | null; group: string; ccd: number; line: number; mode: string } | null>(null)
  const selectedGroup = selected ? groupKey(selected) : ''
  useEffect(() => {
    const previous = previousView.current
    previousView.current = { id: selectedId, group: selectedGroup, ccd, line, mode }
    const targetingLine = previous?.id === selectedId && pendingCoordinate.current?.lineId
    const preserveX = targetingLine || (fixedView && previous && raw && previous.id !== selectedId
      && previous.group === selectedGroup && previous.ccd === ccd && previous.line === line && previous.mode === mode)
    if (!preserveX) resetX()
    if (!targetingLine) resetY()
    clearCursor()
    if (!targetingLine) setLocateValue('')
  }, [selectedId, selectedGroup, ccd, line, mode])

  useLayoutEffect(() => {
    if (!hasSettledList || (selectedId ? !active || !hasSettledDetail : visibleRecords.length > 0 || hasExplicitTarget)) return
    persist({
      fileGroup: currentGroup, sourceKind, search, angleFilter, selectedId, overlayIds, priorityId,
      multiMode, showRecords, recordLocked, ccd, line, mode, exposureStart, exposureEnd,
      ...viewState, fixedView, followPoint, viewLine, locateValue
    })
  }, [scopeKey, userId, hasSettledList, hasSettledDetail, active, visibleRecords, hasExplicitTarget, restoreApplied, currentGroup, sourceKind,
    search, angleFilter, selectedId, overlayIds, priorityId, multiMode, showRecords, recordLocked, ccd, line, mode,
    exposureStart, exposureEnd, viewState, fixedView, followPoint, viewLine, locateValue])

  // Run after the record/CCD reset and only for the successfully loaded request.
  useEffect(() => {
    if (!selectedId || active?.id !== selectedId || !hasSettledList || !hasSettledDetail || !curves.length) return
    const snapshot = takeViewport(selectedId)
    if (!snapshot) return
    restoreViewport(snapshot)
    setFixedView(snapshot.fixedView)
    setFollowPoint(snapshot.followPoint)
    setViewLine(snapshot.viewLine)
    setLocateValue(snapshot.locateValue)
  }, [active, selectedId, hasSettledList, hasSettledDetail, curves, raw, multiView])

  const selectRecord = (record: SpectrumRecordSummary, additive = false, range = false) => {
    if (!hasSettledList || (recordLocked && record.id !== selectedId)) return
    cancelRestore()
    if (range && sampleView && selectedId) {
      const anchor = visibleRecords.findIndex(item => item.id === selectedId)
      const end = visibleRecords.findIndex(item => item.id === record.id)
      const ids = visibleRecords.slice(Math.min(anchor, end), Math.max(anchor, end) + 1).map(item => item.id)
      if (ids.length > 8) return onToast('最多可同时查看 8 条谱带')
      dispatch({ type: 'range', ids })
      return
    }
    if (additive && sampleView) {
      if (selectedId && record.id.split(':')[0] !== selectedId.split(':')[0])
        return onToast('叠加来源的坐标和单位不可比，请分别查看')
      if (record.id !== selectedId && !overlayIds.includes(record.id) && overlayIds.length >= 7)
        return onToast('最多可同时查看 8 条谱带')
      dispatch({ type: 'overlay', id: record.id })
      return
    }
    pendingCoordinate.current = null
    pendingLine.current = priorityLine && viewLine && selectedGroup === groupKey(record) && record.id !== selectedId
      ? { recordId: record.id, lineId: viewLine } : null
    dispatch({ type: 'select', record, preserveBand: fixedView && selectedGroup === groupKey(record), angle: Number(angleFilter) })
  }
  const changeFile = (group: string, opened?: { sha: string; path: string }, recordId?: string) => {
    setAcknowledgedNotice('')
    setOpenedByOperator(true)
    pendingCoordinate.current = null
    pendingLine.current = null
    multiTableScroll.current = 0
    catalog.openFile(group, opened, recordId)
  }
  const moveRecord = (delta: number) => {
    if (!selectedId || !visibleRecords.length) return
    const index = visibleRecords.findIndex((item) => item.id === selectedId)
    selectRecord(visibleRecords[Math.max(0, Math.min(visibleRecords.length - 1, index + delta))])
  }
  const moveBand = (delta: number) => {
    if (!active) return
    if (raw) {
      const next = Math.max(0, Math.min(Number(active.layout?.ccd_count ?? 1) - 1, ccd + delta))
      if (next !== ccd) {
        setViewLine('')
        setCcd(next)
      }
    } else dispatch({ type: 'line', line: Math.max(0, Math.min((active.line_count ?? 1) - 1, line + delta)) })
  }
  const changeViewMode = () => {
    dispatch({ type: 'view', multi: !multiView })
    setTool('crosshair')
    clearCursor()
  }
  const loadMulti = () => {
    if (rangeSelection.length === 1 || (!rangeSelection.length && displayIds.length < 2)) {
      onToast('当前只选定了单个记录，按住 Shift 选择连续记录，或按住 Ctrl 逐条选择')
      return
    }
    dispatch({ type: 'loadMulti' })
    setTool('crosshair')
  }
  const locateDatum = (curve: SpectrumPlotCurve, datum: SpectrumPlotCurve['data'][number], followLine = false) => {
    if (!followLine) {
      const half = fullXSpan / Math.max(4, zoomX) / 2
      setAxisRange('x', limitSpectrumRange({ ...view, xMin: datum.x - half, xMax: datum.x + half }, fullRange))
      setTool('crosshair')
    } else if ((datum.x < xStart || datum.x > xEnd) && fullXSpan > xSpan) {
      // Keep the selected scale (including pixel modes) until a marker leaves the view.
      pan(((xStart + xEnd) / 2 - datum.x) / (fullXSpan - xSpan), 0)
    }
    setCursor({ curveId: curve.id, curveLabel: curve.label, x: 54 + ((datum.x - xStart) / (xEnd - xStart || 1)) * 872,
      y: 330 - ((datum.y - yStart) / (yEnd - yStart || 1)) * 288, datum })
    setLocked(true)
  }
  useEffect(() => {
    const pending = pendingCoordinate.current
    if (!pending || pending.recordId !== selectedId || pending.ccd !== ccd || !hasSettledDetail || busy || calibrating
      || !selectedId || details[selectedId]?.ccd?.position !== pending.ccd) return
    const curve = curves.find((item) => item.id === selectedId)
    const target = pending.lineId ? calibration?.positions[pending.lineId]?.point ?? pending.point : pending.point
    const datum = curve?.data.find((item) => item.point.point_index === target)
    if (!curve || !datum) return
    pendingCoordinate.current = null
    locateDatum(curve, datum, !!pending.lineId)
  }, [curves, selectedId, ccd, hasSettledDetail, busy, calibrating, calibration])
  const locate = () => {
    if (locateValue.includes(',')) {
      const coordinate = parseCcdCoordinate(locateValue)
      const indices = Array.isArray(active?.layout?.ccd_indices) ? active.layout.ccd_indices as number[]
        : Array.from({ length: Number(active?.layout?.ccd_count ?? 0) }, (_, index) => index)
      const turnIndices = active?.layout?.band_turn_indices as Array<number | null> | undefined
      const currentTurn = turnIndices?.[ccd]
      const position = coordinate ? indices.findIndex((physical, index) => physical === coordinate.ccd && (!turnIndices || turnIndices[index] === currentTurn)) : -1
      if (!coordinate || position < 0 || coordinate.point >= Number(active?.layout?.points_per_ccd ?? 0))
        {onToast('CCD 坐标超出安装范围，请输入 CCD序号,点位，例如 2,123');return false}
      if (!selectedId) return false
      pendingCoordinate.current = { recordId: selectedId, ccd: position, point: coordinate.point }
      if (position === ccd && !busy && details[selectedId]?.ccd?.position === position) {
        const curve = curves.find((item) => item.id === selectedId)
        const datum = curve?.data.find((item) => item.point.point_index === coordinate.point)
        if (curve && datum) { pendingCoordinate.current = null; locateDatum(curve, datum) }
      } else setCcd(position)
      return true
    }
    if(!locateValue.trim())return false
    const target = Number(locateValue)
    const curve = curves.find((item) => item.priority) ?? curves[0]
    if (!curve?.data.length || !Number.isFinite(target)) return false
    const waves = pointCoordinates ? curve.data.filter(item => validWave(item.point.wavelength_nm)) : []
    const distance = (item: typeof curve.data[number]) =>
      Math.abs((waves.length ? Number(item.point.wavelength_nm) : item.x) - target)
    const datum = (waves.length ? waves : curve.data).reduce((best, item) => distance(item) < distance(best) ? item : best)
    locateDatum(curve, datum)
    return true
  }
  const left = nativeX(xStart), right = nativeX(xEnd)
  const exportVisible = () => canExport && active && !busy && saveOutput(active, 'csv', record => api.exportSpectrum(token, record.id, {
    ccd,
    line,
    exposureStart: exposureEnabled ? exposureStart : undefined,
    exposureEnd: exposureEnabled ? exposureEnd : undefined,
    xMin: Math.min(left, right),
    xMax: Math.max(left, right),
    referenceShift, referenceOffsetPoints: record.reference_offset_points, intensityMode: record.intensity_mode
  }), path => `当前可见范围已保存：${path}`)
  const printVisible = ({ printScope, printLayers, printScale, printPaper }: SpectrumPrintSettings) => canExport && active && !busy && saveOutput(active, 'pdf', record => api.printSpectrumPdf(token, record.id, {
    print_scope: raw ? printScope : 'visible',
    intensity_mode: record.intensity_mode,
    print_layers: raw ? printLayers : ['curve'],
    print_scale: raw ? printScale : 'fit_long',
    paper: printPaper,
    visible_x_min: Math.min(left, right),
    visible_x_max: Math.max(left, right),
    visible_y_min: yStart,
    visible_y_max: yEnd,
    ccd,
    line,
    mode,
    reference_shift: referenceShift, reference_offset_points: record.reference_offset_points,
    selected_record_ids: displayIds,
    priority_record_id: priorityId ?? selectedId ?? undefined,
    frame_phase: 'burn',
    frame_index: 0,
    exposure_start: exposureEnabled ? exposureStart : undefined,
    exposure_end: exposureEnabled ? exposureEnd : undefined
  }), (path, result) => `谱图 PDF 已保存：${path}；${result.curveCount} 条曲线，${result.pointCount} 个可见点`)

  const observationLines: NonNullable<SpectrumRecord['observation_lines']> = displayLines(active?.observation_lines ??
    methodLines.filter(item => item.enabled).map(item => ({
      id: item.id, element: item.element, line_type: item.line_type, theoretical_wavelength_nm: item.wavelength_nm,
      wavelength_nm: item.actual_wavelength_nm ?? item.wavelength_nm, ccd_index: null, point_index: null,
      exposure_start_frame: item.exposure_start_frame, exposure_end_frame: item.exposure_end_frame,
    })))
  const canCalibrate = raw && active && active.method_compatible !== false && !busy && !calibrating
  const correct = async (scope: 'reference' | 'all') => {
    if (!canCalibrate || !selectedId) return
    const isCurrent = beginCalibration()
    if (!isCurrent()) return
    setCalibrating(true)
    try {
      const priorPositions = Object.fromEntries(Object.values(calibration?.positions ?? {})
        .flatMap(item => item.point === null ? [] : [[item.id, item.point]]))
      const result = await api.calibrateSpectrum(token, active.id, ccd, scope,
        exposureEnabled ? [exposureStart, exposureEnd] : undefined, priorPositions, methodVersionId)
      if (!isCurrent()) return
      const found = result.positions.filter(item => item.found === true)
      const failed = result.positions.filter(item => item.found === false)
      const reference = found.find(item => item.reference)
      if (found.length) {
        const positions = { ...calibration?.positions }
        for (const item of result.positions) {
          // A failed search may still carry a valid reference-adjusted position.
          if (item.point != null || !positions[item.id]) positions[item.id] = item
        }
        setCalibrations(prior => ({
          ...prior,
          [calibrationKey]: {
            shift: reference?.reference_shift ?? prior[calibrationKey]?.shift,
            positions,
          }
        }))
        const selectedPosition = scope === 'all' && viewLine ? positions[viewLine] : undefined
        const target = selectedPosition ??
          (scope === 'all' ? found.find(item => !item.reference) : reference) ?? found[0]
        if (target.ccd !== null && target.point !== null) {
          pendingCoordinate.current = { recordId: selectedId, ccd: target.ccd, point: target.point, lineId: target.id }
          if (observationLines.some(item => item.id === target.id)) setViewLine(target.id)
          setCcd(target.ccd)
        }
      }
      const label = scope === 'reference' ? '参考线已校正' : `已校正 ${found.length} 条谱线`
      onToast(failed.length
        ? `${found.length ? label + '，' : ''}${failed.length === 1 ? failed[0].element : `${failed.length} 条谱线`}未找到有效峰，保留原位置`
        : label)
    } catch (error) {
      if (isCurrent()) {
        onToast(error instanceof Error ? error.message : '谱线校正失败')
      }
    } finally {
      if (isCurrent()) setCalibrating(false)
    }
  }
  const shortcuts = useRef<HTMLDivElement>(null)
  const lineSelector = useRef<HTMLSelectElement>(null)
  useButtonShortcuts(shortcuts, true, lineSelector)
  type ObservationLine = typeof observationLines[number]
  const linePosition = (item: ObservationLine, ignoreCorrection = false) => {
    const corrected = ignoreCorrection ? undefined : calibration?.positions[item.id]
    const count = Number(active?.layout?.points_per_ccd ?? 0)
    if (corrected?.ccd != null && corrected.point != null && corrected.point >= 0 && corrected.point < count) {
      return { position: corrected.ccd, target: corrected.point }
    }
    const storedIndices = active?.layout?.ccd_indices as number[] | undefined
    const indices = storedIndices?.length ? storedIndices :
      Array.from({ length: Number(active?.layout?.ccd_count ?? 0) }, (_, index) => index)
    let physical = item.ccd_index
    let point = item.point_index
    if (physical == null || point == null) {
      const coefficients = active?.layout?.ws_cof as number[] | undefined
      const gaps = active?.layout?.gap_points as number[] | undefined
      if (coefficients?.length && count) {
        const step = coefficients[0] * item.wavelength_nm ** 2 + coefficients[1] * item.wavelength_nm + coefficients[2]
        for (const index of indices) {
          const left = index * count + (gaps ?? []).slice(0, index).reduce((sum, value) => sum + value, 0)
          if (step < left || step > left + count - 1) continue
          physical = index; point = Math.round(step - left)
          break
        }
      }
    }
    if (physical == null || point == null) return null
    const position = indices.findIndex((index, slot) => index === physical && (!turnIndices || turnIndices[slot] === turnIndices[ccd]))
    const target = Math.round(point)
    return position >= 0 && target >= 0 && target < count ? { position, target } : null
  }
  const detectorPointCount = Number(active?.layout?.points_per_ccd ?? 0)
  const canMoveLine = (item: ObservationLine, delta: number) => {
    const location = linePosition(item)
    return Boolean(canCalibrate && !isDispersion && location?.position === ccd &&
      location.target + delta >= 0 && location.target + delta < detectorPointCount)
  }
  const moveLine = (item: ObservationLine, delta: number) => {
    const location = linePosition(item)
    if (!selectedId || !location || !canMoveLine(item, delta)) return
    pendingCoordinate.current = { recordId: selectedId, ccd: location.position, point: location.target + delta, lineId: item.id }
    setViewLine(item.id)
    setCalibrations(prior => {
      const previous = prior[calibrationKey]
      const positions = { ...previous?.positions }
      const next = (positions[item.id]?.point ?? location.target) + delta
      if (next < 0 || next >= detectorPointCount) return prior
      for (const line of item.line_type === 'baseline' ? observationLines : [item]) {
        const original = linePosition(line, true)
        if (!original) continue
        const shifted = (positions[line.id]?.point ?? original.target) + delta
        if (shifted < 0 || shifted >= detectorPointCount) continue
        const wavelength = original.position === ccd ? active?.ccd?.points[shifted]?.wavelength_nm ?? null : null
        const reference = line.line_type === 'baseline'
        positions[line.id] = {
          id: line.id, element: line.element, reference, ccd: original.position, point: shifted,
          expected_point: original.target, offset_points: shifted - original.target, found: null, wavelength_nm: wavelength,
          reference_shift: reference && wavelength !== null
            ? (line.theoretical_wavelength_nm ?? line.wavelength_nm) - wavelength : null,
        }
      }
      return { ...prior, [calibrationKey]: { shift: positions[item.id]?.reference_shift ?? previous?.shift, positions } }
    })
  }
  const moveSelectedLine = useEffectEvent((event: KeyboardEvent) => {
    if (event.defaultPrevented || event.isComposing || !event.ctrlKey || event.altKey || event.metaKey || event.shiftKey ||
      (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight')) return
    if ((event.target !== lineSelector.current && event.target instanceof Element &&
      event.target.closest('input, textarea, select, [contenteditable], [role="menu"]')) ||
      document.querySelector('dialog[open]')) return
    const item = observationLines.find(line => line.id === viewLine)
    if (!item) return
    const delta = event.key === 'ArrowLeft' ? -1 : 1
    if (canMoveLine(item, delta)) {
      event.preventDefault()
      moveLine(item, delta)
    }
  })
  useEffect(() => {
    const handle = (event: KeyboardEvent) => moveSelectedLine(event)
    window.addEventListener('keydown', handle)
    return () => window.removeEventListener('keydown', handle)
  }, [])
  const chooseLine = (id: string, restore = false, restoredLocation?: { position: number; target: number }) => {
    setViewLine(id)
    const item = observationLines.find(item => item.id === id)
    setLocateValue(item ? String(item.wavelength_nm) : '')
    if (!item || !active || !selectedId) return
    const location = restoredLocation ?? linePosition(item, restore)
    if (!location) return onToast('当前谱图没有可用于该谱线的有效 CCD 点位')
    const { position, target } = location
    pendingCoordinate.current = { recordId: selectedId, ccd: position, point: target, lineId: id }
    if (position !== ccd) setCcd(position)
    if (item.exposure_start_frame && item.exposure_end_frame && exposureEnabled &&
      (item.exposure_start_frame !== exposureStart || item.exposure_end_frame !== exposureEnd)) {
      dispatch({ type: 'exposure', start: item.exposure_start_frame, end: item.exposure_end_frame })
    } else if (position === ccd && !(restore && calibration)) {
      const curve = curves.find(curve => curve.id === selectedId)
      const datum = curve?.data.find(item => item.point.point_index === target)
      if (curve && datum) { pendingCoordinate.current = null; locateDatum(curve, datum, true) }
    }
  }
  useEffect(() => {
    const pending = pendingLine.current
    if (!pending || pending.recordId !== active?.id || busy || !observationLines.some(item => item.id === pending.lineId)) return
    pendingLine.current = null
    chooseLine(pending.lineId)
  }, [active, busy, observationLines])
  const observerCurve = curves.find(curve => curve.id === selectedId)
  const markers = raw ? observationLines.flatMap(item => {
    const location = linePosition(item)
    const datum = location?.position === ccd && observerCurve?.data.find(value => value.point.point_index === location.target)
    return datum ? [{ key: item.id, position: datum.x, kind: 'located' as const,
      label: `${item.element} ${item.wavelength_nm.toFixed(4)} nm`, selected: viewLine === item.id, select: () => chooseLine(item.id) }] : []
  }) : []
  const hasRawFrames = Boolean(active && raw && storageMode !== 'averaged' &&
    (exposureEnabled || selected?.available?.dark))
  const canFollowPoint = !multiView && hasRawFrames && selected?.format !== 'cdt'
  const following = followPoint && canFollowPoint
  const follow = useSpectrumPointFollow(following && Boolean(active) && !detailError, `${active?.id}:${ccd}`,
    cursor?.curveId === active?.id ? cursor?.datum.point.point_index ?? null : null, locked)
  const openSpectrumMenu: SpectrumContextHandler = (event, point, marker) => {
    if (!active) return
    if (marker) setViewLine(marker)
    menu.open(event, { owner: viewOwner, point, marker })
  }
  const currentMenu = menu.target?.data.owner === viewOwner ? menu.target : null
  const menuLine = observationLines.find(item => item.id === currentMenu?.data.marker)
  const restorePosition = (id: string, all: boolean) => {
    invalidateCalibration()
    setCalibrating(false)
    pendingCoordinate.current = null
    const item = calibration?.positions[id]
    const reference = Object.values(calibration?.positions ?? {}).find(line => line.reference)
    const referenceOffset = reference?.point != null && reference.expected_point != null
      ? reference.point - reference.expected_point : 0
    const restoredReference = all || item?.reference
    const count = Number(active?.layout?.points_per_ccd ?? 0)
    const bounded = (point: number, offset: number) => {
      const shifted = point + offset
      return shifted >= 0 && shifted < count ? shifted : point
    }
    const restoredPoint = item?.expected_point == null ? null
      : bounded(item.expected_point, restoredReference ? 0 : referenceOffset)
    const restore = (line: SpectrumCalibrationPosition, point: number): SpectrumCalibrationPosition => ({
      ...line, point, found: null, offset_points: line.expected_point == null ? null : point - line.expected_point,
      wavelength_nm: null, reference_shift: null,
    })
    setCalibrations(prior => {
      const next = { ...prior }
      if (all) delete next[calibrationKey]
      else if (calibration) {
        const positions = { ...calibration.positions }
        if (restoredReference && referenceOffset) {
          for (const [key, line] of Object.entries(positions)) {
            if (key !== id && line.point != null) {
              positions[key] = restore(line, bounded(line.point, -referenceOffset))
            }
          }
        }
        if (item && restoredPoint != null) positions[id] = restore(item, restoredPoint)
        next[calibrationKey] = { shift: restoredReference ? undefined : calibration.shift, positions }
      }
      return next
    })
    chooseLine(id, true, !all && item?.ccd != null && restoredPoint != null
      ? { position: item.ccd, target: restoredPoint } : undefined)
  }
  const extraMenu: MenuGroup = canFollowPoint ? [{ label: '显示分时', checked: following, run: () => {
    if (!following) {
      const point = locked ? cursor : currentMenu?.data.point ?? null
      setCursor(point)
      follow.openAt(point?.datum.point.point_index ?? null)
    }
    setFollowPoint(!following)
  } }] : []
  const openFileMenu = (event: React.MouseEvent) => fileMenu.open(event, null)
  const menuGroups = menuLine ? spectralLineMenuGroups(observationLines, menuLine, item => chooseLine(item.id),
    { label: '优先显示', checked: priorityLine, run: () => {
      setPriorityLine(!priorityLine)
      if (!priorityLine) chooseLine(menuLine.id)
      else setLocked(false)
    } }, [
      { label: '移向短波', disabled: !canMoveLine(menuLine, -1), run: () => moveLine(menuLine, -1) },
      { label: '移向长波', disabled: !canMoveLine(menuLine, 1), run: () => moveLine(menuLine, 1) },
    ], [
      { label: '还原实际位置', run: () => restorePosition(menuLine.id, false) },
      { label: '还原全部位置', run: () => restorePosition(menuLine.id, true) }
    ]) : spectrumMenuGroups(raw && active ? {
      current: ccd, indices: Array.from({ length: Number(active.layout?.ccd_count ?? 0) }, (_, index) => index),
      choose: index => moveBand(index - ccd)
    } : undefined, view, fullRange, zoomView, { label: '固定视图', checked: fixedView, run: () => setFixedView(value => !value) }, extraMenu)
  const pickPlotPoint = (picked?: SpectrumPlotCursor) => {
    if (picked) setCursor(picked)
    if (viewing === 'evaporation' && picked) {
      setLocateValue(`${(active?.ccd?.index ?? ccd) + 1},${picked.datum.point.point_index + 1}`)
      setLocked(false)
    } else setLocked(value => !value)
  }
  return <div className="page-content spectrum-viewer-page legacy-viewing-page" data-viewing={viewing}
    data-source-sha={preview ? '' : active?.source_sha256 ?? ''} data-file-group={preview ? '' : currentGroup}
    data-testid={viewing==='evaporation'?'evaporation-spectrum-page':'spectrum-viewer-page'}>
    <SpectrumFrame switching={switching}>
    {!preview && <CompensationNotice notice={selected?.compensation_notice} />}
    {!preview && active?.method_notice && (!openedByOperator || active.method_compatible === false && acknowledgedNotice === noticeKey) &&
      <p role="status" className="spectral-notice">{active.method_notice}</p>}
    </SpectrumFrame>
    {!preview && active?.method_notice && openedByOperator && acknowledgedNotice !== noticeKey && <ViewerDialog width={480} title="谱文件与当前方法不符" onClose={() => setAcknowledgedNotice(noticeKey)}>
      <p>{active.method_notice}</p><div className="viewer-dialog-actions"><button className="primary-button" onClick={() => setAcknowledgedNotice(noticeKey)}>继续查看</button></div>
    </ViewerDialog>}
    {currentMenu && active && <ContextMenu target={currentMenu} close={menu.close}
      label={menuLine ? '谱线位置菜单' : '谱图菜单'} groups={menuGroups} />}
    {fileMenu.target && <ContextMenu target={fileMenu.target} close={fileMenu.close} label="谱文件菜单" groups={[[
      { label: '选择谱文件', disabled: recordLocked, run: () => setOperation('files') },
      ...(sampleView ? [{ label: multiView ? '切换单样品查看' : '切换多样品查看', disabled: busy, run: changeViewMode }] : []),
      ...(!showRecords ? [{ label: '显示样品列表', run: () => dispatch({ type: 'list', visible: true }) }] : [])
    ]]} />}
    <PageFileActions target={actionsTarget}>
      <OpenLegacyFile onBusyChange={setOpeningFile} onCmtPreview={setPreview} token={token} purpose={viewing==='evaporation'?'evaporation':'spectra'} label={viewing==='evaporation'?'打开蒸发文件':'打开谱文件'} disabled={busy||recordLocked}
        onSpectral={result => {
          setPreview(null)
          changeFile(result.file_group, undefined, result.record_id)
        }}
        onSample={viewing !== 'spectra' ? undefined : sample => {
          if (!sample.task_id || !sample.sample_ids[0]) throw new Error('未找到样品文件对应的采集记录')
          setPreview(null)
          changeFile(sample.file_group ?? `task:${sample.task_id}`, undefined, `sample:${sample.sample_ids[0]}`)
          if (sample.warning) onToast(sample.warning)
        }} onOpened={(result,path)=>{
        setPreview(current => current?.source_sha256 === result.source_sha256 ? current : null)
        changeFile(`raw:${result.source_sha256}`, { sha: result.source_sha256, path })
      }}/><button className="secondary-button" disabled={!canExport||!active||busy} onClick={()=>void exportVisible()}><Download size={14}/>导出</button>
      <button className="secondary-button" disabled={busy} onClick={catalog.refresh}><RefreshCw size={14}/>刷新</button>
    </PageFileActions>
    <LegacyViewingDesk>
      {preview && <CmtOpeningPreview data={preview} saving={openingFile} />}
      <div ref={shortcuts} inert={!!preview} className="legacy-view-top" role="toolbar" aria-label="谱线与曝光操作" tabIndex={showRecords ? undefined : 0}
        onContextMenu={showRecords ? undefined : event => {
          if (!(event.target as Element).closest('input,select')) openFileMenu(event)
        }}>
        <label>选择谱线:<select ref={lineSelector} aria-label="选择谱线" value={viewLine} disabled={!observationLines.length||busy||calibrating}
          title={raw && !isDispersion ? 'Ctrl + 左右方向键移线，即时生效。移动参考基线时其余谱线同步移动。F6 会重新寻峰。' : undefined}
          onChange={event=>chooseLine(event.target.value)}>{observationLines.map(item=><option value={item.id} key={item.id}>{item.element} {item.wavelength_nm}</option>)}<option value="" aria-label="取消选择"/></select></label>
        <label>定位谱线:<input aria-label="定位谱线" value={locateValue} disabled={!active||busy||calibrating}
          title="输入波长、点位或 CCD,点位，按回车定位" onChange={event=>setLocateValue(event.target.value)}
          onKeyDown={event=>{if(event.key==='Enter'&&locateValue.trim()){event.preventDefault();locate()}}}/></label>
        {showExposure&&<label>曝光区间:<ExposureIntervalInput recordId={selectedId} start={exposureStart} end={exposureEnd}
          max={maxExposure} restoreInvalidOnEnter={viewing === 'evaporation'} disabled={busy||!exposureEnabled} onCommit={(start, end) => dispatch({ type: 'exposure', start, end })}/></label>}
        <span className="legacy-toolbar-separator" aria-hidden="true"/>
        {raw && <>
          <SpectroscopyToolButton icon="sample-input" label="录入样品编号" disabled={!sampleNumberingEnabled}
            onClick={()=>setOperation('numbering')}/>
          <SpectroscopyToolButton icon="reference-correction" label="校参考线"
            aria-keyshortcuts="F5" disabled={isDispersion || !canCalibrate} onClick={() => void correct('reference')} />
          <SpectroscopyToolButton icon="line-correction" label="校正谱线"
            aria-keyshortcuts="F6" disabled={!canCalibrate} onClick={() => void correct('all')} />
        </>}
        <span className="legacy-toolbar-separator" aria-hidden="true"/>
        <SpectroscopyToolButton icon="close" label="关闭谱图查看" disabled={!onClose || (!multiView && calibrating)} onClick={onClose}/>
        {!raw&&active?.matrix_kind==='peak_back'&&<label>显示<select aria-label="结果数据显示" value={mode} onChange={event=>dispatch({ type: 'mode', mode: event.target.value as typeof mode })}><option value="peak">峰值</option><option value="back">背景</option></select></label>}
      </div>
      <div inert={!!preview} className={`legacy-view-body spectrum-viewer-layout${showRecords?'':' left-hidden'}`}>
        {showRecords&&<SpectrumRecordList key={currentGroup} token={token} listRevision={listRevision} currentMethodVersionId={currentMethodVersionId} visibleRecords={visibleRecords} selectedId={selectedId} displayIds={rangeSelection.length ? rangeSelection : displayIds} selectRecord={selectRecord} recordLocked={recordLocked}
          bandStorageMode={selectedBand?.storage_mode}
          evaporation={viewing==='evaporation'} loadMulti={multiView ? loadMulti : undefined}
          canLockRecords={sampleView && visibleRecords.some(record => Boolean(record.sample_name))}
          toggleLock={()=>dispatch({ type: 'lock', locked: !recordLocked })}
          onEditSampleNumbers={sampleNumberingEnabled ? () => setOperation('numbering') : undefined}
          onClearSampleNumbers={sampleNumberingEnabled ? () => setOperation('clear-numbering') : undefined}
          onHide={()=>dispatch({ type: 'list', visible: false })} onContextMenu={openFileMenu}/>}
        <section className="legacy-view-center spectrum-workbench" inert={switching} aria-busy={switching}>
          <SpectrumFrame switching={switching}>
          {detailError?<div className="auth-error" role="alert">{detailError}<button onClick={()=>void loadDetails()}>重试读取</button></div>:!active?
            <SpectrumPlaceholder heading={busy ? '正在读取谱图…' : viewing === 'evaporation' ? '暂无蒸发曲线' : '暂无谱图'}>
              {!busy && (viewing === 'evaporation' ? '打开蒸发文件，或从左侧选择一条谱图记录。' : '打开谱文件，或从左侧选择一条谱图记录。')}
            </SpectrumPlaceholder>:<>
              <SpectrumViewToolbar
                moveRecord={moveRecord}
                visibleRecords={visibleRecords}
                selectedId={selectedId}
                moveBand={moveBand}
                raw={raw}
                ccd={ccd}
                active={active}
                line={line}
                fit={resetX}
                zoom={zoomView}
                resetY={resetY}
                recordLocked={recordLocked}
                multiView={multiView}
                 pixelScale={pixelScale} pixelMode={pixelMode} tool={tool} setTool={setTool}
                 zoomLevel={{x:zoomX,y:viewState.zoomY}} busy={busy||calibrating}
                 print={multiView ? undefined : () => setOperation('print')}
              />

          <div className="spectrum-point-layout">
            <div className="spectrum-point-plot" ref={plotRef}>
          <LegacySpectrumSurface title={`${multiView?'':`记录号：[${selected?.band_id??active.record_index}] ${active.band_name?'谱带名称':'样品编号'}：[${active.band_name||sampleNumberLabel(active.sample_name, active)}] `}${(selectedBand || selected?.task_kind === 'evaporation') && active.angle_deg != null ? `转角 [${active.angle_deg}°] ` : ''}CCD序号：[${Number(active.ccd?.index??ccd)+1}]${showExposure?` 曝光区间：[${active.exposure_segment?.start??1}-${active.exposure_segment?.end??maxExposure}]`:''}`}
            ccdIndex={active.ccd?.index ?? ccd} curves={curves} xMin={xStart} xMax={xEnd} yMin={yStart} yMax={yEnd} cursor={cursor} locked={locked} tool={tool} onCursor={setCursor} onToggleLock={pickPlotPoint}
            onPointerPresence={follow.plotPresence}
            onPan={pan} onBox={boxSelect}
            onSpectrumContext={openSpectrumMenu} showGrayscale={raw} upperTable={raw && multiView ?
              <SpectrumMultiTable visibleRecords={visibleRecords} details={details} active={active}
                overlay={displayIds.length > 1} curves={curves} cursor={cursor} priorityId={priorityId ?? selectedId}
                setPriorityId={id => dispatch({ type: 'priority', id })} selectRecord={selectRecord}
                multiTableScroll={multiTableScroll} /> : undefined}>
                <SpectrumPlot frameIdentity={JSON.stringify([displayIds, ccd, line, exposureStart, exposureEnd, mode])}
                  fitContainer stretch wavelengthAxis={raw && !isDispersion} fractionalX={!raw && !pointCoordinates && xSpan < 5}
                  curves={curves}
                  xStart={xStart}
                  xEnd={xEnd}
                  yStart={yStart}
                  yEnd={yEnd}
                  tool={tool}
                  cursor={cursor}
                  locked={locked}
                  xAxisLabel={
                    pointCoordinates && raw ? 'CCD 点位' : curves.some((curve) => curve.data.some((item) => item.point.wavelength_nm != null))
                      ? '波长 (nm)'
                      : raw
                        ? 'CCD 点位'
                        : '步长 / 点位'
                  }
                  yAxisLabel={
                    mode === 'peak' ? '峰值' : mode === 'back' ? '背景' : mode === 'value' ? '结果值' : active.intensity_mode==='legacy_2_0_2' ? '旧版积分强度' : '强度 (ADC)'
                  }
                  onCursor={setCursor}
                  onPointerPresence={follow.plotPresence}
                  onToggleLock={pickPlotPoint}
                  onPan={pan} panEnabled={false}
                  onBoxSelect={boxSelect}
                  onZoomY={factor => zoomView('y', factor)} markers={markers} onSpectrumContext={openSpectrumMenu}
                />
          </LegacySpectrumSurface>
            </div>
            {following && <SpectrumPointPanel target={{ token, recordId: active.id, ccd: active.ccd?.position ?? ccd,
              referenceOffsetPoints: active.reference_offset_points, sampleName: active.sample_name ?? '', bandName: active.band_name ?? '', onToast, canOutput: canExport }}
              follow={follow} onClose={() => setFollowPoint(false)} />}
          </div>
          </>}
          </SpectrumFrame>
        </section>
      </div>
    </LegacyViewingDesk>
    {(operation === 'numbering' || operation === 'clear-numbering') &&
      <SpectrumSampleNumbersDialog token={token} canUseFiles={canUseSampleFiles} group={currentGroup} mode={operation === 'numbering' ? 'edit' : 'clear'}
        onSaved={catalog.applyNumbers} onClose={closeOperation}/>}
    {operation === 'files' && <SpectrumFileDialog picker={filePicker} busy={busy} recordLocked={recordLocked}
      changeFile={changeFile} onClose={closeOperation} />}
    <SpectrumPrintDialog open={operation === 'print'} raw={raw} disabled={!canExport || !active || busy}
      screenProfiles={screenProfiles} screenProfileId={screenProfileId} setScreenProfileId={setScreenProfileId}
      onPrint={printVisible} onClose={closeOperation} />
  </div>
}
