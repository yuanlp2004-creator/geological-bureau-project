import { OpenLegacyFile } from '../../components/OpenLegacyFile'
import { PageFileActions } from '../../components/PageFileActions'
import { Activity, Download, RefreshCw } from 'lucide-react'
import { useCallback, useEffect, useEffectEvent, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useButtonShortcuts } from '../../components/useButtonShortcuts'
import { api, type SpectrumRecord, type SpectrumRecordSummary } from '../../api'
import { NumericInput as EmptyableNumberInput } from '../../components/NumericInput'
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
import type { SpectrumCalibrationPosition, SpectrumFileSummary, SpectrumSampleNumbers } from '../../api/spectrumViewer'
import { SpectrumSampleNumbersDialog } from '../../components/SpectrumSampleNumbersDialog'
import type { SpectralLine } from '../../api/methods'
import { parseCcdCoordinate } from '../../components/legacyObservation'
import { ViewerDialog } from './ViewerDialog'
import { limitSpectrumRange } from '../../components/spectrumZoom'
import { buildWorkbenchScopeKey, type SpectrumViewerSnapshot } from '../../stores/workbenchStore'
import { useSpectrumRestoration } from './useSpectrumRestoration'
import { useSpectrumRequest, type SettledSpectrumRequest } from './useSpectrumRequest'
import { useSpectrumOutput } from './useSpectrumOutput'
import { useSpectrumViewport } from './useSpectrumViewport'

const groupKey = (item: SpectrumRecordSummary) => item.file_group_key || (item.task_id ? `task:${item.task_id}` : `${item.kind}:${item.source_sha256}`)
const compareRecords = (a: SpectrumRecordSummary, b: SpectrumRecordSummary) =>
  (a.turn_index ?? 0) - (b.turn_index ?? 0) || (a.repeat_index ?? a.record_index) - (b.repeat_index ?? b.record_index)

type SampleNumberMap = Record<string, SpectrumSampleNumbers['records'][number]>

function displaySampleNumber<T extends { id: string; sample_name?: string | null }>(record: T, numbers: SampleNumberMap): T {
  const label = numbers[record.id]
  return label ? { ...record, sample_name: label.sample_name, sample_no: label.sample_no } : record
}

type ViewerProps = {
  token: string; onToast: (message: string) => void; onClose?: () => void; actionsTarget?: HTMLElement | null
  viewing?: 'spectra' | 'evaporation'; initialFileGroup?: string; initialRecordId?: string; canExport?: boolean
  userId?: number; permissionsKey?: string; currentMethodVersionId?: number | null; canNumberSamples?: boolean; canUseSampleFiles?: boolean
}

type ViewerOperation = 'files' | 'frames' | 'print' | 'numbering' | 'clear-numbering'

const defaultMode = (record: SpectrumRecordSummary): SpectrumViewerSnapshot['mode'] =>
  record.kind !== 'result' ? 'mean' : record.matrix_kind === 'peak_back' ? 'peak' : 'value'

export function SpectrumViewerPage(props: ViewerProps) {
  const scopeKey = props.userId === undefined ? null : buildWorkbenchScopeKey({
    userId: props.userId, permissionsKey: props.permissionsKey ?? '',
    page: props.viewing ?? 'spectra', methodVersionId: props.currentMethodVersionId
  })
  return <SpectrumViewer key={JSON.stringify([scopeKey, props.initialFileGroup, props.initialRecordId])} {...props} scopeKey={scopeKey} />
}

function SpectrumViewer({ token, onToast, onClose, actionsTarget, viewing = 'spectra', initialFileGroup = '', initialRecordId,
  canExport = false, canNumberSamples = false, canUseSampleFiles = false, currentMethodVersionId, userId, scopeKey }: ViewerProps & { scopeKey: string | null }) {
  const hasExplicitTarget = Boolean(initialFileGroup || initialRecordId)
  const [useInitialTarget, setUseInitialTarget] = useState(hasExplicitTarget)
  const [showRecords,setShowRecords]=useState(true)
  const [fileGroup,setFileGroup]=useState(initialFileGroup)
  const [fileSources,setFileSources]=useState<SpectrumFileSummary[]>([])
  const [fileNames,setFileNames]=useState<Record<string,string>>({})
  const [multiMode,setMultiMode]=useState<'auto'|'single'|'multi'>('auto')
  const [dialog,setDialog]=useState<{ name: ViewerOperation; owner: string | null } | null>(null)
  const [methodLines,setMethodLines]=useState<SpectralLine[]>([])
  const [loadedMethodVersionId, setLoadedMethodVersionId] = useState<number>()
  const [acknowledgedNotice, setAcknowledgedNotice] = useState('')
  const [openedByOperator, setOpenedByOperator] = useState(hasExplicitTarget)
  const [rangeSelection, setRangeSelection] = useState<string[]>([])
  const [viewLine,setViewLine]=useState('')
  const [detailError,setDetailError]=useState('')
  const [pageRecords, setPageRecords] = useState<SpectrumRecordSummary[]>([])
  const [sampleNumbers, setSampleNumbers] = useState<SampleNumberMap>({})
  const [sourceKind, setSourceKind] = useState('all')
  const [search, setSearch] = useState('')
  const [listRevision, setListRevision] = useState(0)
  const [settledList, setSettledList] = useState<SettledSpectrumRequest | null>(null)
  const [records, setRecords] = useState<SpectrumRecordSummary[]>([])
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [overlayIds, setOverlayIds] = useState<string[]>([])
  const [details, setDetails] = useState<Record<string, SpectrumRecord>>({})
  const [priorityId, setPriorityId] = useState<string | null>(null)
  const [ccd, setCcd] = useState(0)
  const [line, setLine] = useState(0)
  const [mode, setMode] = useState<'mean' | 'peak' | 'back' | 'value'>('mean')
  const [angleFilter, setAngleFilter] = useState<string>('all')
  const [[exposureStart, exposureEnd], setExposure] = useState<[number, number]>([1, 1])
  const [calibrations, setCalibrations] = useState<Record<string, {
    shift?: number; positions: Record<string, SpectrumCalibrationPosition>
  }>>({})
  const [calibrating, setCalibrating] = useState(false)
  const [cursor, setCursor] = useState<SpectrumPlotCursor | null>(null)
  const [locked, setLocked] = useState(false)
  const [recordLocked,setRecordLocked] = useState(false)
  const [locateValue, setLocateValue] = useState('')
  const pendingCoordinate = useRef<{ recordId: string; ccd: number; point: number } | null>(null)
  const pendingLine = useRef<{ recordId: string; lineId: string } | null>(null)
  const [framePhase, setFramePhase] = useState<'burn' | 'dark'>('burn')
  const [frameNumber, setFrameNumber] = useState(1)
  const [frameVisible, setFrameVisible] = useState(false)
  const [followPoint, setFollowPoint] = useState(viewing === 'evaporation')
  const [fixedView, setFixedView] = useState(true)
  const [priorityLine, setPriorityLine] = useState(true)
  const menu = useContextMenu<{ owner: string; point: SpectrumPlotCursor | null; marker?: string }>()
  const fileMenu = useContextMenu<null>()
  const [printScope, setPrintScope] = useState<'visible' | 'ccd'>('visible')
  const [printLayers, setPrintLayers] = useState<Array<'curve' | 'grayscale'>>(['curve'])
  const [printScale, setPrintScale] = useState<'fit_long' | 'fit_short' | 'ccd_10x'>('fit_long')
  const [printPaper, setPrintPaper] = useState<'A4' | 'A3' | 'Letter'>('A4')
  const [listBusy, setListBusy] = useState(false)
  const [detailBusy, setDetailBusy] = useState(false)
  const [openingFile, setOpeningFile] = useState(false)
  const [settledDetail, setSettledDetail] = useState<SettledSpectrumRequest | null>(null)
  const openingRequestedGroup = Boolean(useInitialTarget && initialFileGroup && fileGroup === initialFileGroup &&
    sourceKind === 'all' && !search && angleFilter === 'all')
  const openingRequestedRecord = Boolean(useInitialTarget && initialRecordId && !initialFileGroup && !fileGroup &&
    sourceKind === 'all' && !search && angleFilter === 'all')
  const listQuery = JSON.stringify([token, viewing, fileGroup, sourceKind, search, angleFilter, listRevision])

  const restoreFilters = useCallback((snapshot: SpectrumViewerSnapshot) => {
    setFileGroup(snapshot.fileGroup)
    setSourceKind(snapshot.sourceKind)
    setSearch(snapshot.search)
    setAngleFilter(snapshot.angleFilter)
  }, [])
  const { queryReady, restoreApplied, isSessionCurrent, cancelRestore, matchList, hasPendingViewport, takeViewport, persist }
    = useSpectrumRestoration(scopeKey, userId, hasExplicitTarget, restoreFilters)
  const { begin: beginList, invalidate: invalidateList } = useSpectrumRequest(listQuery, isSessionCurrent)

  const loadRecords = useCallback(async () => {
    if (!queryReady) return
    const isCurrent = beginList()
    if (!isCurrent()) return
    setListBusy(true)
    try {
      const scope=viewing==='evaporation'?'evaporation':'all', angle=angleFilter==='all'?undefined:Number(angleFilter)
      const files=await api.spectrumFiles(token,scope,sourceKind,search,angle)
      if (!isCurrent()) return
      let chosen=files.find(item=>item.key===fileGroup)??(openingRequestedGroup || openingRequestedRecord ? undefined : files[0])
      let requestedId = openingRequestedGroup || openingRequestedRecord ? initialRecordId : undefined
      if (!chosen && openingRequestedGroup && fileGroup.startsWith('task:')) {
        const matching = await api.spectrumRecords(token, sourceKind, angle, 0, search, scope, fileGroup)
        if (!isCurrent()) return
        const first = matching.find(item => item.id === requestedId) ?? matching.sort(compareRecords)[0]
        if (first) {
          chosen = files.find(item => item.key === groupKey(first))
          requestedId ??= first.id
        }
      }
      if (openingRequestedRecord && requestedId) {
        for (let offset = 0; !chosen; offset += 100) {
          const page = await api.spectrumRecords(token, sourceKind, angle, offset, requestedId, scope)
          if (!isCurrent()) return
          const match = page.find(item => item.id === requestedId)
          if (match) chosen = files.find(item => item.key === groupKey(match))
          if (match || page.length < 100) break
        }
      }
      const next:SpectrumRecordSummary[]=[]
      if(chosen){
        for(let offset=0;;offset+=100){
          const page=await api.spectrumRecords(token,sourceKind,angle,offset,search,scope,chosen.key)
          if (!isCurrent()) return
          next.push(...page)
          if(page.length<100)break
        }
      }
      if (!isCurrent()) return
      const filtered = viewing==='evaporation' ? next.filter(item=>item.format==='edt'||item.task_kind==='evaporation') : next
      const firstRecord = [...filtered].sort(compareRecords)[0]
      const freshIds = new Set(next.map(item => item.id))
      setFileSources(files)
      setPageRecords(filtered)
      setRecords(current => [...current.filter(item => !freshIds.has(item.id)), ...next])
      setSampleNumbers(current => Object.fromEntries(Object.entries(current).filter(([id]) => !freshIds.has(id))))
      setSettledList({ query: listQuery, isCurrent })
      const restoring = matchList(filtered, firstRecord)
      if (restoring) {
        const { snapshot, restored, record, missing } = restoring
        if (missing) onToast(record
          ? '原选中谱图记录已不存在，已切换至首条记录'
          : '原选中谱图记录已不存在，当前没有可查看的记录')
        setSelectedId(record?.id ?? null)
        if (restored) {
          const ids = new Set(filtered.map(item => item.id))
          const maxExposure = Math.max(1, restored.burn_count ?? 1)
          const start = Math.min(snapshot.exposureStart, maxExposure)
          setOverlayIds(snapshot.overlayIds.filter(id => ids.has(id)))
          setPriorityId(snapshot.priorityId && ids.has(snapshot.priorityId) ? snapshot.priorityId : restored.id)
          setMultiMode(snapshot.multiMode)
          setShowRecords(snapshot.showRecords)
          setRecordLocked(snapshot.recordLocked)
          setCcd(Math.min(snapshot.ccd, Math.max(0, (restored.ccd_count ?? 1) - 1)))
          setLine(snapshot.line)
          setMode(snapshot.mode)
          setExposure([start, Math.max(start, Math.min(snapshot.exposureEnd, maxExposure))])
        } else {
          setPriorityId(record?.id ?? null)
          if (record) {
            setMode(defaultMode(record))
            setExposure([1, Math.max(1, record.burn_count ?? 1)])
          }
        }
        return
      }
      const first = requestedId
        ? filtered.find(item => item.id === requestedId)?.id ?? null
        : firstRecord?.id ?? null
      setSelectedId(current => filtered.some(item=>item.id===current) ? current : first)
      setPriorityId(current => filtered.some(item=>item.id===current) ? current : first)
    } catch (error) {
      if (isCurrent()) onToast(error instanceof Error ? error.message : '无法读取谱图记录')
    } finally {
      if (isCurrent()) setListBusy(false)
    }
  }, [queryReady, token, onToast, sourceKind, angleFilter, search, viewing, fileGroup, openingRequestedGroup, openingRequestedRecord, initialRecordId, listQuery, beginList, matchList])

  useLayoutEffect(() => {
    void loadRecords()
  }, [loadRecords])
  const selected = records.find((item) => item.id === selectedId) ?? null
  const raw = selected != null && selected.kind !== 'result'
  const exposureEnabled = raw && Boolean(selected?.available?.burn)
  useEffect(()=>{
    if (hasPendingViewport(selectedId)) return
    setOverlayIds([]);setViewLine('')
    if (selected) setMode(defaultMode(selected))
    setExposure([1, Math.max(1, selected?.burn_count ?? 1)])
  },[selectedId])

  const displayIds = useMemo(() => {
    if (!selectedId) return []
    if (!raw) return [selectedId]
    return Array.from(new Set([selectedId, ...overlayIds])).slice(0, 8)
  }, [selectedId, overlayIds, raw])
  const hasSettledList = settledList?.query === listQuery && settledList.isCurrent()
  const referencedMethod = currentMethodVersionId ?? loadedMethodVersionId
  const rawReference = Object.values(calibrations[`${selectedId}:`]?.positions ?? {}).find(position => position.reference)
  const methodVersionId = selected?.kind === 'raw' && selected.format !== 'wdt' ? referencedMethod : undefined
  const referencePointDelta = methodVersionId ? -(rawReference?.offset_points ?? 0) : 0
  const detailQuery = JSON.stringify([listQuery, methodVersionId, referencePointDelta, hasSettledList, displayIds, ccd, line, raw, exposureEnabled, exposureStart, exposureEnd])
  const { begin: beginDetail, invalidate: invalidateDetail } = useSpectrumRequest(detailQuery, isSessionCurrent)
  const { begin: beginCalibration, invalidate: invalidateCalibration } = useSpectrumRequest(detailQuery, isSessionCurrent)
  const hasSettledDetail = settledDetail?.query === detailQuery && settledDetail.isCurrent()

  const loadDetails = useCallback(async () => {
    if (!hasSettledList || !displayIds.length) {
      setDetailBusy(false)
      setDetailError('')
      return
    }
    const isCurrent = beginDetail()
    if (!isCurrent()) return
    invalidateCalibration()
    setCalibrating(false)
    setDetailBusy(true);setDetails({});setDetailError('');setCursor(null);setLocked(false)
    try {
      const loaded = await Promise.all(
        displayIds.map(async (id) => {
          const summary = records.find((item) => item.id === id)
          const nextCcd = Math.max(0, Math.min((summary?.ccd_count ?? 1) - 1, ccd))
          const params = {
            ccd: nextCcd,
            line,
            detail: 'summary' as const, methodVersionId, referenceOffsetPoints: referencePointDelta,
            intensityMode: summary?.kind==='raw'?'legacy_2_0_2' as const:'stored' as const,
            exposureStart: raw && exposureEnabled ? exposureStart : undefined,
            exposureEnd: raw && exposureEnabled ? exposureEnd : undefined
          }
          const record = await api.spectrum(token, id, params)
          if (record.id !== id) throw new Error('返回的谱图记录与选择不一致')
          return [id, record] as const
        })
      )
      if (!isCurrent()) return
      const coordinateKinds = new Set(
        loaded.map(([, item]) => item.coordinate_system ?? (item.kind === 'raw' ? 'legacy_wavelength' : 'result_index'))
      )
      if (coordinateKinds.size > 1) throw new Error('叠加来源的坐标和单位不可比，请取消叠加后分别查看')
      setDetails(Object.fromEntries(loaded))
      setSettledDetail({ query: detailQuery, isCurrent })
      setFrameVisible(false)
      setCursor(null)
      setLocked(false)
    } catch (error) {
      if (isCurrent()) {setDetailError(error instanceof Error ? error.message : '无法读取谱图数据');onToast(error instanceof Error ? error.message : '无法读取谱图数据')}
    } finally {
      if (isCurrent()) setDetailBusy(false)
    }
    return isCurrent()
  }, [token, onToast, methodVersionId, referencePointDelta, displayIds, records, ccd, line, raw, exposureEnabled, exposureStart, exposureEnd, detailQuery, hasSettledList, beginDetail, invalidateCalibration])
  useLayoutEffect(() => {
    void loadDetails()
  }, [loadDetails])

  const loadedActive = selectedId && settledDetail?.query === detailQuery ? (details[selectedId] ?? null) : null
  const active = useMemo(() => loadedActive && (loadedActive.kind==='result'||loadedActive.ccd?.position===ccd)
    ? displaySampleNumber(loadedActive, sampleNumbers) : null, [loadedActive, ccd, sampleNumbers])
  const selectedGroupKey = fileSources.some(item => item.key === fileGroup) ? fileGroup : selected ? groupKey(selected) : ''
  const requestedGroupMissing = (openingRequestedGroup || openingRequestedRecord) && !selectedGroupKey
  const currentGroup = selectedGroupKey || (requestedGroupMissing ? '' : fileSources[0]?.key ?? '')
  const visibleRecords = useMemo(() => pageRecords.filter(item => groupKey(item) === currentGroup)
    .map(item => displaySampleNumber(item, sampleNumbers)).sort(compareRecords), [pageRecords, currentGroup, sampleNumbers])
  const displayedRecords = useMemo(() => records.map(item => displaySampleNumber(item, sampleNumbers)), [records, sampleNumbers])
  const multiTableScroll = useRef(0)
  const attachMultiTable = useCallback((node: HTMLDivElement | null) => {
    if (!node) return
    node.scrollTop = multiTableScroll.current
    const step = (direction: number) => {
      const rowHeight = node.querySelector<HTMLTableRowElement>('tbody tr')?.offsetHeight
      if (rowHeight) node.scrollTop = (Math.round(node.scrollTop / rowHeight) + direction) * rowHeight
    }
    const wheel = (event: WheelEvent) => {
      if (event.ctrlKey || !event.deltaY) return
      event.preventDefault()
      step(Math.sign(event.deltaY))
    }
    const keydown = (event: KeyboardEvent) => {
      if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return
      event.preventDefault()
      step(event.key === 'ArrowUp' ? -1 : 1)
    }
    node.addEventListener('wheel', wheel, { passive: false })
    node.addEventListener('keydown', keydown)
    return () => {
      node.removeEventListener('wheel', wheel)
      node.removeEventListener('keydown', keydown)
    }
  }, [])
  const groups=fileSources
  const sampleView = viewing === 'spectra' && (selected?.format === 'cdt' || selected?.format === 'cmt' || selected?.task_kind === 'sample')
  const isFullTimeSample = selected?.format === 'cmt' || (selected?.task_kind === 'sample' && selected.storage_mode === 'full_interval')
  const multiView = sampleView && (multiMode === 'multi' || (multiMode === 'auto' && (selected?.format === 'cdt' || isFullTimeSample)))
  const isDispersion = selected?.format === 'wdt' || selected?.format === 'dispersion'
  const showExposure = raw && (isFullTimeSample || (!multiView && !sampleView))
  useEffect(()=>{
    setMethodLines([]);setLoadedMethodVersionId(undefined);setViewLine('')
    if(!selected||selected.kind==='sample')return
    let cancelled=false
    void api.currentMethod(token).then(current=>{if(!cancelled){setMethodLines(current.referenced_version?.lines??[]);setLoadedMethodVersionId(current.referenced_version?.id)}}).catch(()=>{})
    return ()=>{cancelled=true}
  },[token,selected?.kind,currentMethodVersionId])
  const maxExposure = Math.max(1, Number(active?.ignition?.burn_count ?? selected?.burn_count ?? 1))
  const visibleFrame = frameVisible ? active?.frame_detail : null
  const outputKey = JSON.stringify([detailQuery, canExport, mode, visibleFrame?.phase, visibleFrame?.index])
  const { busy: outputBusy, save: saveOutput } = useSpectrumOutput(outputKey, isSessionCurrent, onToast)
  const busy = listBusy || detailBusy || openingFile || outputBusy
  const sampleNumberingEnabled = Boolean(canNumberSamples && currentGroup && active && !busy && (
    selected?.format === 'cdt' || selected?.format === 'cmt' || selected?.task_kind === 'sample'
  ))
  const viewOwner = JSON.stringify([detailQuery, visibleFrame?.phase, visibleFrame?.index])
  const operation = dialog && (dialog.owner === null || dialog.owner === detailQuery) ? dialog.name : null
  const setOperation = (name: ViewerOperation) => setDialog({ name, owner: name === 'files' ? null : detailQuery })
  const closeOperation = () => setDialog(current => current === dialog ? null : current)
  useLayoutEffect(() => {
    setDialog(current => current?.owner != null && current.owner !== detailQuery ? null : current)
  }, [detailQuery])
  useLayoutEffect(() => { menu.close() }, [viewOwner, menu.close])
  const availableFrames = Number(active?.ignition?.[framePhase === 'burn' ? 'burn_count' : 'dark_count'] ?? 0)
  const validFrameNumber = Number.isInteger(frameNumber) && frameNumber >= 1 && frameNumber <= availableFrames
  const turnIndices = active?.layout?.band_turn_indices as Array<number | null> | undefined
  const calibrationKey = `${selectedId}:${turnIndices?.[ccd] ?? ''}`
  const calibration = calibrations[calibrationKey]
  const referenceShift = methodVersionId ? 0 : calibration?.shift ?? 0
  const noticeKey = JSON.stringify([currentGroup, methodVersionId])

  useLayoutEffect(() => {
    setCalibrations({})
  }, [selectedId, token])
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
    token, active, raw, multiView, selectedId, displayIds, details, records: displayedRecords, priorityId, mode, frameVisible,
    referenceShift, clearCursor, onToast,
  })
  const { xMin: xStart, xMax: xEnd, yMin: yStart, yMax: yEnd } = view

  const previousView = useRef<{ id: string | null; group: string; ccd: number; line: number; mode: string } | null>(null)
  const selectedGroup = selected ? groupKey(selected) : ''
  useEffect(() => {
    const previous = previousView.current
    previousView.current = { id: selectedId, group: selectedGroup, ccd, line, mode }
    const preserveX = fixedView && previous && raw && previous.id !== selectedId
      && previous.group === selectedGroup && previous.ccd === ccd && previous.line === line && previous.mode === mode
    if (!preserveX) resetX()
    resetY()
    clearCursor()
    setLocateValue('')
  }, [selectedId, selectedGroup, ccd, line, mode])

  useLayoutEffect(() => {
    if (!hasSettledList || (selectedId ? !active || !hasSettledDetail : pageRecords.length > 0 || hasExplicitTarget)) return
    persist({
      fileGroup: currentGroup, sourceKind, search, angleFilter, selectedId, overlayIds, priorityId,
      multiMode, showRecords, recordLocked, ccd, line, mode, exposureStart, exposureEnd,
      ...viewState, fixedView, followPoint, viewLine, locateValue
    })
  }, [scopeKey, userId, hasSettledList, hasSettledDetail, active, pageRecords, hasExplicitTarget, restoreApplied, currentGroup, sourceKind,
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
      setMultiMode('multi')
      setRangeSelection(ids)
      return
    }
    setRangeSelection([])
    if (additive && sampleView) {
      setMultiMode('multi')
      toggleOverlay(record.id)
      return
    }
    pendingCoordinate.current = null
    pendingLine.current = priorityLine && viewLine && selectedGroup === groupKey(record) && record.id !== selectedId
      ? { recordId: record.id, lineId: viewLine } : null
    setOverlayIds([])
    setSelectedId(record.id)
    setPriorityId(record.id)
    setCcd(fixedView && record.kind !== 'result' && selectedGroup === groupKey(record) ? Math.min(ccd, Math.max(0, (record.ccd_count ?? 1) - 1)) : 0)
    setLine(0)
    setFrameVisible(false)
    setMode(defaultMode(record))
  }
  const changeFile = (group: string) => {
    cancelRestore()
    setRangeSelection([])
    setAcknowledgedNotice('')
    setOpenedByOperator(true)
    setUseInitialTarget(false)
    // Explicitly reopening a file also refreshes its paginated catalog.
    invalidateList()
    invalidateDetail()
    setListRevision(value => value + 1)
    setPageRecords([])
    setDetails({})
    setDetailError('')
    setSelectedId(null)
    setPriorityId(null)
    setOverlayIds([])
    setCursor(null)
    setLocked(false)
    setMultiMode('auto')
    setFrameVisible(false)
    setCcd(0)
    setLine(0)
    setMode('mean')
    pendingCoordinate.current = null
    pendingLine.current = null
    multiTableScroll.current = 0
    setFileGroup(group)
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
    } else setLine((current) => Math.max(0, Math.min((active.line_count ?? 1) - 1, current + delta)))
  }
  const toggleOverlay = (id: string) => {
    if (id === selectedId) return
    if (selectedId && id.split(':')[0] !== selectedId.split(':')[0])
      return onToast('叠加来源的坐标和单位不可比，请分别查看')
    if (!overlayIds.includes(id) && overlayIds.length >= 7)
      return onToast('最多可同时查看 8 条谱带')
    setOverlayIds((current) =>
      current.includes(id)
        ? current.filter((item) => item !== id)
        : current.length < 7 ? [...current, id] : current
    )
  }
  const changeViewMode = () => {
    setRangeSelection([])
    setMultiMode(multiView ? 'single' : 'multi')
    setTool('crosshair')
    clearCursor()
    if (multiView) {
      setOverlayIds([])
      setPriorityId(selectedId)
    }
  }
  const loadMulti = () => {
    if (rangeSelection.length > 1) {
      setOverlayIds(rangeSelection.filter(id => id !== selectedId))
      setRangeSelection([])
      setPriorityId(selectedId)
      setTool('crosshair')
      return
    }
    if (displayIds.length < 2 || rangeSelection.length === 1) {
      onToast('当前只选定了单个记录，按住 Shift 选择连续记录，或按住 Ctrl 逐条选择')
      return
    }
    setPriorityId(selectedId)
    setTool('crosshair')
    void loadDetails()
  }
  const loadFrame = async () => {
    if (!active || !raw || !selectedId || !validFrameNumber) return
    const isCurrent = beginDetail()
    if (!isCurrent()) return
    invalidateCalibration()
    setCalibrating(false)
    setDetailBusy(true)
    setCursor(null);setLocked(false)
    try {
      const next = await api.spectrum(token, active.id, {
        ccd,
        line,
        detail: 'frame', methodVersionId, referenceOffsetPoints: referencePointDelta,
        phase: framePhase,
        frame: frameNumber - 1
      })
      if (!isCurrent()) return
      if (next.id !== active.id) throw new Error('返回的原始帧与选择不一致')
      setDetails((current) => ({ ...current, [selectedId]: next }))
      setSettledDetail({ query: detailQuery, isCurrent })
      setFrameVisible(true)
      setMode('mean')
      return true
    } catch (error) {
      if (isCurrent()) onToast(error instanceof Error ? error.message : '原始帧不可用')
    } finally {
      if (isCurrent()) setDetailBusy(false)
    }
  }
  const locateDatum = (curve: SpectrumPlotCurve, datum: SpectrumPlotCurve['data'][number]) => {
    const half = fullXSpan / Math.max(4, zoomX) / 2
    setAxisRange('x', limitSpectrumRange({ ...view, xMin: datum.x - half, xMax: datum.x + half }, fullRange))
    setCursor({ curveId: curve.id, curveLabel: curve.label, x: 54 + ((datum.x - xStart) / (xEnd - xStart || 1)) * 872,
      y: 330 - ((datum.y - yStart) / (yEnd - yStart || 1)) * 288, datum })
    setLocked(true)
    setTool('crosshair')
  }
  useEffect(() => {
    const pending = pendingCoordinate.current
    if (!pending || pending.recordId !== selectedId || pending.ccd !== ccd || !hasSettledDetail || busy || calibrating
      || !selectedId || details[selectedId]?.ccd?.position !== pending.ccd) return
    const curve = curves.find((item) => item.id === selectedId)
    const datum = curve?.data.find((item) => item.point.point_index === pending.point)
    if (!curve || !datum) return
    pendingCoordinate.current = null
    locateDatum(curve, datum)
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
    const datum = curve.data.reduce((best, item) =>
      Math.abs(Number(pointCoordinates ? item.point.wavelength_nm ?? item.point.point_index ?? item.x : item.x) - target)
        < Math.abs(Number(pointCoordinates ? best.point.wavelength_nm ?? best.point.point_index ?? best.x : best.x) - target) ? item : best
    )
    locateDatum(curve, datum)
    return true
  }
  const exportVisible = () => canExport && active && !busy && saveOutput(active, 'csv', record => api.exportSpectrum(token, record.id, {
    ccd,
    line,
    detail: visibleFrame ? 'frame' : 'summary',
    phase: visibleFrame?.phase === 'dark' ? 'dark' : 'burn',
    frame: visibleFrame?.index ?? 0,
    exposureStart: !visibleFrame && raw && exposureEnabled ? exposureStart : undefined,
    exposureEnd: !visibleFrame && raw && exposureEnabled ? exposureEnd : undefined,
    xMin: nativeX(xStart),
    xMax: nativeX(xEnd),
    referenceShift, referenceOffsetPoints: record.reference_offset_points, intensityMode: record.intensity_mode
  }), path => `当前可见范围已保存：${path}`)
  const printVisible = () => canExport && active && !busy && saveOutput(active, 'pdf', record => api.printSpectrumPdf(token, record.id, {
    print_scope: raw ? printScope : 'visible',
    intensity_mode: record.intensity_mode,
    print_layers: raw ? printLayers : ['curve'],
    print_scale: raw ? printScale : 'fit_long',
    paper: printPaper,
    visible_x_min: nativeX(xStart),
    visible_x_max: nativeX(xEnd),
    visible_y_min: yStart,
    visible_y_max: yEnd,
    ccd,
    line,
    mode: frameVisible ? 'frame' : mode,
    reference_shift: referenceShift, reference_offset_points: record.reference_offset_points,
    selected_record_ids: frameVisible ? [record.id] : displayIds,
    priority_record_id: priorityId ?? selectedId ?? undefined,
    frame_phase: visibleFrame?.phase === 'dark' ? 'dark' : 'burn',
    frame_index: visibleFrame?.index ?? 0,
    exposure_start: !visibleFrame && raw && exposureEnabled ? exposureStart : undefined,
    exposure_end: !visibleFrame && raw && exposureEnabled ? exposureEnd : undefined
  }), (path, result) => `谱图 PDF 已保存：${path}；${result.curveCount} 条曲线，${result.pointCount} 个可见点`)

  const observationLines: NonNullable<SpectrumRecord['observation_lines']> = active?.observation_lines ??
    methodLines.filter(item => item.enabled).map(item => ({
      id: item.id, element: item.element, line_type: item.line_type, theoretical_wavelength_nm: item.wavelength_nm,
      wavelength_nm: item.actual_wavelength_nm ?? item.wavelength_nm, ccd_index: null, point_index: null,
      exposure_start_frame: item.exposure_start_frame, exposure_end_frame: item.exposure_end_frame,
    }))
  const canCalibrate = raw && active && !busy && !frameVisible && !calibrating
  const correct = async (scope: 'reference' | 'all') => {
    if (!canCalibrate || !selectedId) return
    const isCurrent = beginCalibration()
    if (!isCurrent()) return
    setCalibrating(true)
    try {
      const priorPositions = Object.fromEntries(Object.values(calibration?.positions ?? {})
        .flatMap(item => item.point === null ? [] : [[item.id, item.point]]))
      const result = await api.calibrateSpectrum(token, active.id, ccd, scope,
        exposureEnabled ? [exposureStart, exposureEnd] : undefined, priorPositions)
      if (!isCurrent()) return
      const found = result.positions.filter(item => item.found === true)
      const failed = result.positions.filter(item => item.found === false)
      const reference = found.find(item => item.reference)
      if (found.length) {
        setCalibrations(prior => ({
          ...prior,
          [calibrationKey]: {
            shift: reference?.reference_shift ?? prior[calibrationKey]?.shift,
            positions: Object.fromEntries(result.positions.map(item => [item.id, item]))
          }
        }))
        const target = found.find(item => item.id === viewLine) ??
          (scope === 'all' ? found.find(item => !item.reference) : reference) ?? found[0]
        if (target.ccd !== null && target.point !== null) {
          pendingCoordinate.current = { recordId: selectedId, ccd: target.ccd, point: target.point }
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
  useButtonShortcuts(shortcuts)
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
    const isReference = item.line_type === 'baseline'
    const positions = { ...calibration?.positions }
    for (const line of isReference ? observationLines : [item]) {
      const original = linePosition(line, true)
      const current = linePosition(line)
      if (!original || !current) continue
      const shifted = current.target + delta
      if (shifted < 0 || shifted >= detectorPointCount) continue
      const wavelength = current.position === ccd ? active?.ccd?.points[shifted]?.wavelength_nm ?? null : null
      const reference = line.line_type === 'baseline'
      positions[line.id] = {
        id: line.id, element: line.element, reference, ccd: current.position, point: shifted,
        expected_point: original.target, offset_points: shifted - original.target, found: null, wavelength_nm: wavelength,
        reference_shift: reference && wavelength !== null
          ? (line.theoretical_wavelength_nm ?? line.wavelength_nm) - wavelength : null,
      }
    }
    pendingCoordinate.current = { recordId: selectedId, ccd: location.position, point: location.target + delta }
    setViewLine(item.id)
    setCalibrations(prior => ({
      ...prior,
      [calibrationKey]: { shift: positions[item.id]?.reference_shift ?? calibration?.shift, positions },
    }))
  }
  const moveSelectedLine = useEffectEvent((event: KeyboardEvent) => {
    if (event.defaultPrevented || event.isComposing || !event.ctrlKey || event.altKey || event.metaKey || event.shiftKey ||
      (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight')) return
    if ((event.target instanceof Element && event.target.closest('input, textarea, select, [contenteditable], [role="menu"]')) ||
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
    pendingCoordinate.current = { recordId: selectedId, ccd: position, point: target }
    if (position === ccd) {
      const curve = curves.find(curve => curve.id === selectedId)
      const datum = curve?.data.find(item => item.point.point_index === target)
      if (curve && datum) { pendingCoordinate.current = null; locateDatum(curve, datum) }
    } else setCcd(position)
    if (item.exposure_start_frame && item.exposure_end_frame && selected?.available?.burn) {
      setExposure([item.exposure_start_frame, item.exposure_end_frame])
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
  const hasRawFrames = Boolean(active && raw && selected?.storage_mode !== 'averaged' &&
    (selected?.available?.burn || selected?.available?.dark))
  const canFollowPoint = viewing === 'evaporation' && hasRawFrames && selected?.format !== 'cdt' && !multiView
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
    setCalibrations(prior => {
      const next = { ...prior }
      if (all) delete next[calibrationKey]
      else if (calibration) {
        const positions = { ...calibration.positions }
        if (restoredReference && referenceOffset) {
          for (const [key, line] of Object.entries(positions)) {
            if (key !== id && line.point != null) {
              positions[key] = { ...line, point: bounded(line.point, -referenceOffset), found: null }
            }
          }
        }
        if (item && restoredPoint != null) positions[id] = { ...item, point: restoredPoint, found: null }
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
  const frameActions: MenuGroup = viewing !== 'evaporation' && hasRawFrames ? [{ label: '查看原始帧', disabled: busy, run: () => {
    setFramePhase(visibleFrame ? (visibleFrame.phase === 'dark' ? 'dark' : 'burn') : selected?.available?.burn ? 'burn' : 'dark')
    setFrameNumber((visibleFrame?.index ?? 0) + 1)
    setOperation('frames')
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
  const plottedCurves = new Map(curves.map(curve => [curve.id, curve]))
  const multiTable = multiView && (
    <div className="legacy-multi-point-table" role="region" aria-label="多样品同点强度" tabIndex={0}
      ref={attachMultiTable} onScroll={event => { multiTableScroll.current = event.currentTarget.scrollTop }}>
      <table className="legacy-view-table">
        <thead><tr><th>记录号</th><th>样品编号</th><th>样品序号</th><th>积分强度</th></tr></thead>
        <tbody>{(displayIds.length > 1 ? visibleRecords.filter(record => plottedCurves.has(record.id)) : visibleRecords).map(record => {
          const curve = plottedCurves.get(record.id)
          const sameCcd = details[record.id]?.ccd?.index === active?.ccd?.index
          const datum = cursor && sameCcd ? curve?.data.find(item => item.point.point_index === cursor.datum.point.point_index) : null
          const choose = () => curve ? setPriorityId(record.id) : selectRecord(record)
          return <tr key={record.id} aria-selected={record.id === (priorityId ?? selectedId)} onClick={choose}>
            <td>{record.band_id ?? record.record_index}</td>
            <td>{record.sample_name ?? ''}</td>
            <td>{record.sample_no === 0 ? '' : record.sample_no ?? (record.repeat_index == null ? '—' : record.repeat_index + 1)}</td>
            <td data-record-id={record.id}>{datum?.y.toFixed(6) ?? ''}</td>
          </tr>
        })}</tbody>
      </table>
    </div>
  )
  return <div className="page-content spectrum-viewer-page legacy-viewing-page" data-viewing={viewing} data-source-sha={active?.source_sha256??''} data-file-group={currentGroup} data-testid={viewing==='evaporation'?'evaporation-spectrum-page':'spectrum-viewer-page'}>
    {active?.method_notice && !openedByOperator && <p role="status" className="spectral-notice">{active.method_notice}</p>}
    {active?.method_notice && openedByOperator && acknowledgedNotice !== noticeKey && <ViewerDialog title="谱文件与当前方法不符" onClose={() => setAcknowledgedNotice(noticeKey)}>
      <p>{active.method_notice}</p><button className="primary-button" onClick={() => setAcknowledgedNotice(noticeKey)}>继续查看</button>
    </ViewerDialog>}
    {currentMenu && active && <ContextMenu target={currentMenu} close={menu.close}
      label={menuLine ? '谱线位置菜单' : '谱图菜单'} groups={menuLine ? menuGroups : [...menuGroups, frameActions]} />}
    {fileMenu.target && <ContextMenu target={fileMenu.target} close={fileMenu.close} label="谱文件菜单" groups={[[
      { label: '选择谱文件', disabled: recordLocked, run: () => setOperation('files') },
      ...(sampleView ? [{ label: multiView ? '切换单样品查看' : '切换多样品查看', disabled: busy, run: changeViewMode }] : []),
      ...(!showRecords ? [{ label: '显示样品列表', run: () => setShowRecords(true) }] : [])
    ]]} />}
    <PageFileActions target={actionsTarget}>
      <OpenLegacyFile onBusyChange={setOpeningFile} token={token} purpose={viewing==='evaporation'?'evaporation':'spectra'} label={viewing==='evaporation'?'打开蒸发文件':'打开谱文件'} disabled={busy||recordLocked} onOpened={(result,path)=>{
        setFileNames(current=>({...current,[result.source_sha256]:path.split(/[\\/]/).pop()||path}))
        setSourceKind('raw')
        setSearch(result.source_sha256)
        setAngleFilter('all')
        changeFile(`raw:${result.source_sha256}`)
      }}/><button className="secondary-button" disabled={!canExport||!active||busy} onClick={()=>void exportVisible()}><Download size={14}/>导出</button>
      <button className="secondary-button" disabled={busy} onClick={()=>void loadRecords()}><RefreshCw size={14}/>刷新</button>
    </PageFileActions>
    <LegacyViewingDesk>
      <div ref={shortcuts} className="legacy-view-top" role="toolbar" aria-label="谱线与曝光操作" tabIndex={showRecords ? undefined : 0}
        onContextMenu={showRecords ? undefined : event => {
          if (!(event.target as Element).closest('input,select')) openFileMenu(event)
        }}>
        <label>选择谱线:<select aria-label="选择谱线" value={viewLine} disabled={!observationLines.length||busy} onChange={event=>chooseLine(event.target.value)}><option value=""/>{observationLines.map(item=><option value={item.id} key={item.id}>{item.element} {item.wavelength_nm}</option>)}</select></label>
        <label>定位谱线:<input aria-label="定位谱线" value={locateValue} disabled={!active||busy||calibrating}
          title="输入波长、点位或 CCD,点位，按回车定位" onChange={event=>setLocateValue(event.target.value)}
          onKeyDown={event=>{if(event.key==='Enter'&&locateValue.trim()){event.preventDefault();locate()}}}/></label>
        {showExposure&&<label>曝光区间:<ExposureIntervalInput key={selectedId} start={exposureStart} end={exposureEnd}
          max={maxExposure} restoreInvalidOnEnter={viewing === 'evaporation'} disabled={busy||!exposureEnabled} onCommit={(start, end) => setExposure([start, end])}/></label>}
        <span className="legacy-toolbar-separator" aria-hidden="true"/>
        {raw && <>
          <SpectroscopyToolButton icon="sample-input" label="录入样品编号" disabled={!sampleNumberingEnabled}
            onClick={()=>setOperation('numbering')}/>
          <SpectroscopyToolButton icon="reference-correction" label="校参考线"
            aria-keyshortcuts="F5" disabled={isDispersion || !canCalibrate} onClick={() => void correct('reference')} />
          <SpectroscopyToolButton icon="line-correction" label="校正谱线"
            aria-keyshortcuts="F6" disabled={!canCalibrate} onClick={() => void correct('all')} />
          <SpectroscopyToolButton icon="measure" label="开始测量" disabled/>
          <SpectroscopyToolButton icon="pause" label="暂停测量" disabled/>
        </>}
        <span className="legacy-toolbar-separator" aria-hidden="true"/>
        <SpectroscopyToolButton icon="close" label="关闭谱图查看" disabled={!onClose || (!multiView && calibrating)} onClick={onClose}/>
        {!raw&&active?.matrix_kind==='peak_back'&&<label>显示<select aria-label="结果数据显示" value={mode} onChange={event=>setMode(event.target.value as typeof mode)}><option value="peak">峰值</option><option value="back">背景</option></select></label>}
      </div>
      <div className={`legacy-view-body spectrum-viewer-layout${showRecords?'':' left-hidden'}`}>
        {showRecords&&<SpectrumRecordList key={currentGroup} token={token} currentMethodVersionId={currentMethodVersionId} visibleRecords={visibleRecords} selectedId={selectedId} displayIds={rangeSelection.length ? rangeSelection : displayIds} selectRecord={selectRecord} recordLocked={recordLocked}
          evaporation={viewing==='evaporation'} loadMulti={multiView ? loadMulti : undefined}
          canLockRecords={sampleView && visibleRecords.some(record => Boolean(record.sample_name))}
          toggleLock={()=>setRecordLocked(value=>!value)}
          onEditSampleNumbers={sampleNumberingEnabled ? () => setOperation('numbering') : undefined}
          onClearSampleNumbers={sampleNumberingEnabled ? () => setOperation('clear-numbering') : undefined}
          onHide={()=>setShowRecords(false)} onContextMenu={openFileMenu}/>}
        <section className="legacy-view-center spectrum-workbench">
          {detailError?<div className="auth-error" role="alert">{detailError}<button onClick={()=>void loadDetails()}>重试读取</button></div>:!active?<div className="method-empty"><Activity size={24}/><p>{busy?'正在读取谱图…':'选择一条谱图记录'}</p></div>:<>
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
          <LegacySpectrumSurface title={`${multiView?'':`记录号：[${selected?.band_id??active.record_index}] ${active.band_name?'谱带名称':'样品编号'}：[${active.band_name||active.sample_name||''}] `}CCD序号：[${Number(active.ccd?.index??ccd)+1}]${visibleFrame?` ${visibleFrame.phase==='burn'?'燃烧':'暗'}帧：[${visibleFrame.index+1}]`:showExposure?` 曝光区间：[${active.exposure_segment?.start??1}-${active.exposure_segment?.end??maxExposure}]`:''}`}
            curves={curves} xMin={xStart} xMax={xEnd} yMin={yStart} yMax={yEnd} cursor={cursor} locked={locked} tool={tool} onCursor={setCursor} onToggleLock={pickPlotPoint}
            onPointerPresence={follow.plotPresence}
            onPan={pan} onBox={boxSelect}
            onSpectrumContext={openSpectrumMenu} showGrayscale={raw} upperTable={raw && multiView ? multiTable : undefined}>
                <SpectrumPlot fitContainer stretch fractionalX={!pointCoordinates && xSpan < 5}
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
                    mode === 'peak' ? '峰值' : mode === 'back' ? '背景' : mode === 'value' ? '结果值' : active.intensity_mode==='legacy_2_0_2'&&!frameVisible ? '旧版积分强度' : '强度 (ADC)'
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
        </section>
      </div>
    </LegacyViewingDesk>
    {(operation === 'numbering' || operation === 'clear-numbering') &&
      <SpectrumSampleNumbersDialog token={token} canUseFiles={canUseSampleFiles} group={currentGroup} mode={operation === 'numbering' ? 'edit' : 'clear'}
        onSaved={snapshot => {
          setSampleNumbers(current => ({ ...current, ...Object.fromEntries(snapshot.records.map(item => [item.record_id, item])) }))
          setRecordLocked(false)
          onToast('样品编号已保存')
        }} onClose={closeOperation}/>}
    {operation&&operation!=='numbering'&&operation!=='clear-numbering'&&
      <ViewerDialog title={{files:'选择谱文件',frames:'原始帧',print:'显示与打印'}[operation]} onClose={closeOperation}>
      {operation==='files'&&<div className="viewer-dialog-fields">
        <label>谱文件<select aria-label="当前谱文件" value={currentGroup} disabled={busy||recordLocked} onChange={event=>{
          if(event.target.value===currentGroup)return
          changeFile(event.target.value)
          closeOperation()
        }}>
          {requestedGroupMissing ? <option value="" disabled>{busy ? '正在读取谱图' : '所选谱图已不可用'}</option>
            : !groups.length && <option value="">尚无谱文件</option>}
          {groups.map(item=><option key={item.key} value={item.key}>{item.task_name||fileNames[item.source_sha256]||item.source_filename||`${item.format.toUpperCase()} · ${item.source_sha256.slice(0,10)}`} · {item.record_count} 条</option>)}
        </select></label>
        <label>来源<select aria-label="谱图来源" value={sourceKind} disabled={busy} onChange={event=>{cancelRestore();setSourceKind(event.target.value)}}>
          <option value="all">全部</option><option value="raw">原始谱图</option><option value="result">旧结果</option><option value="sample">新采集样品</option>
        </select></label>
        <label>检索<input aria-label="检索谱图" value={search} onChange={event=>{cancelRestore();setSearch(event.target.value)}}/></label>
        <label>转角<input aria-label="检索转角" value={angleFilter==='all'?'':angleFilter} onChange={event=>{cancelRestore();setAngleFilter(event.target.value||'all')}}/></label>
      </div>}
      {operation==='frames'&&<>
        <div className="viewer-dialog-fields"><label>阶段<select aria-label="原始帧阶段" value={framePhase} onChange={event=>{setFramePhase(event.target.value as typeof framePhase);setFrameNumber(1)}}><option value="burn">燃烧帧</option><option value="dark">暗帧</option></select></label>
          <label>帧序号（1起）<EmptyableNumberInput aria-label="原始帧序号" min={1} max={Math.max(1, availableFrames)} step={1}
            disabled={!availableFrames || busy} value={frameNumber} onValueChange={setFrameNumber}/></label></div>
        <div className="viewer-dialog-actions"><button className="primary-button" disabled={busy||!validFrameNumber||selected?.available?.[framePhase]===false} onClick={async()=>{if(await loadFrame())closeOperation()}}>显示原始帧</button>
          <button className="secondary-button" disabled={busy} onClick={()=>void loadDetails().then(current => { if (current) closeOperation() })}>返回区间均值</button></div>
      </>}
      {operation==='print'&&<>
        <div className="viewer-dialog-fields">
          {raw&&<label>屏幕比例档案<select aria-label="屏幕比例档案" value={screenProfileId} onChange={event=>setScreenProfileId(Number(event.target.value))}>{screenProfiles.map(profile=><option key={profile.id} value={profile.id}>{profile.name} · {profile.screen_width_mm} mm / {profile.screen_resolution_px} px</option>)}</select></label>}
          <label>打印范围<select aria-label="CCD 打印范围" value={printScope} disabled={!raw} onChange={event=>setPrintScope(event.target.value as typeof printScope)}><option value="visible">当前图像</option><option value="ccd">当前 CCD</option></select></label>
          <label>打印内容<select aria-label="CCD 打印内容" value={printLayers.join(',')} disabled={!raw} onChange={event=>setPrintLayers(event.target.value.split(',') as typeof printLayers)}><option value="curve">峰形</option><option value="grayscale">灰度谱带</option><option value="grayscale,curve">灰度与峰形</option></select></label>
          <label>打印比例<select aria-label="CCD 打印比例" value={printScale} disabled={!raw} onChange={event=>setPrintScale(event.target.value as typeof printScale)}><option value="fit_long">纸张宽边</option><option value="fit_short">纸张窄边</option><option value="ccd_10x">十倍 CCD</option></select></label>
          <label>纸型<select aria-label="CCD 打印纸型" value={printPaper} onChange={event=>setPrintPaper(event.target.value as typeof printPaper)}><option>A4</option><option>A3</option><option>Letter</option></select></label>
        </div>
        <button className="primary-button" disabled={!canExport||!active||busy} onClick={()=>void printVisible()}>保存谱图 PDF</button>
      </>}
    </ViewerDialog>}
  </div>
}
