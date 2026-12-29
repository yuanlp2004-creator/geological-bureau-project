import { runPageAction } from '../../layout/runPageAction'
import { displayLines } from '../../components/spectrumLineOrder'
import { Fragment, useEffect, useEffectEvent, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { api, saveFile, type AcquisitionTask, type AnalysisRun, type SpectrumRecord } from '../../api'
import { printAnalysisSpectrum, previewDailyCalibration, saveDailyCalibration, type AnalysisRepeatDefaults, type AnalysisSampleNumber, type AnalysisSampleOption, type AnalysisSpectrum, type CalibrationPreview, type ManualAnalysisPoints, type MeasurementCalibration } from '../../api/analysis'
import { latestMeasurementResult } from '../../api/analysis'
import { ccdLeftStep, stepToWavelength } from '../../components/wavelength'
import { SpectrumInspector, type SpectrumViewRange } from '../../components/SpectrumInspector'
import { SpectroscopyToolButton } from '../../components/SpectroscopyToolButton'
import { useButtonShortcuts } from '../../components/useButtonShortcuts'
import { LegacyViewingDesk } from '../../components/LegacyViewingDesk'
import { useSampleManagement, type ManageSamples } from '../../components/useSampleManagement'
import { RowSelectionArrow } from '../../components/RowSelectionArrow'
import { CompensationNotice, SampleNumber } from '../../components/SampleCompensation'
import { CompletedSampleConcentrations, useSampleConcentrationRows, type PreviewTurnCenters } from '../../components/SampleConcentrationRows'
import type { AnalysisSnapshotSample } from '../../api/coreResponses.generated'
import { analysisSampleLabel } from './analysisSampleNames'
import { SpectrumPointDetails } from '../../components/SpectrumPointDetails'
import { formatSpectrumTime } from '../../components/dateFormat'
import { ViewerDialog } from '../spectra/ViewerDialog'
import { AnalysisSampleNamesDialog } from './AnalysisSampleNamesDialog'
import { SpectralNoticeList } from './AnalysisSpectralNotices'
import { AnalysisExposureControls, useAnalysisExposure } from './AnalysisExposure'
import { useFixedSpectrumView } from '../../components/useFixedSpectrumView'
import { spectralLineMenuGroups } from '../../components/spectrumMenu'
import type { SpectrumPlotMarker } from '../../components/SpectrumPlot'
import { ContextMenu, useContextMenu, type MenuGroup } from '../../components/ContextMenu'
import {
  acquisitionSourceKind, extractMethodStandardNames, resolveSampleSemanticRole, sampleRoleLabels, type SampleRoleEvidence,
} from '../../components/sampleSemanticRole'

type Props = {
  token: string; run: AnalysisRun | null; canReadMethods: boolean; canSaveMethod: boolean; canPrint: boolean; canExecute: boolean
  busy: boolean; switchingRun: boolean; railCollapsed: boolean; paused: boolean; reviewOpen: boolean
  revision: number
  canReadConcentrations: boolean
  onManageSamples?: ManageSamples
  initialSampleId?: number
  sampleSources?: AnalysisSampleOption[]
  repeatDefaults?: AnalysisRepeatDefaults
  sampleNamesOptionsStatus: ReactNode
  onRequestSampleNames: () => void
  onSaveSampleNames: (ids: number[], numbering: AnalysisSampleNumber[] | null) => Promise<boolean>
  onShowRail: () => void; onReview?: () => void
  onViewMerges?: () => void
  onReport?: () => void
  onHideRail: () => void; onPrepare: () => void; onStart: (calibration?: MeasurementCalibration) => void; onPause: () => void; onClose: () => void
  readObservation: (runId: number, sample: number, line: string | null) => Promise<AnalysisSpectrum>
  onObservationReady: (sample: number, line: string, failed?: boolean) => void
  canIntervene: boolean
  adjustedPosition: number | null
  onAdjust: (point: number) => void
  onToast: (message: string) => void; followSample?: boolean
  information?: { expanded: boolean; setExpanded: (value: boolean) => void }
}

function intervalLabel(interval: AnalysisSpectrum['exposure_interval']) {
  return interval ? `[${interval[0]}-${interval[1]}]` : ''
}

function previewCenters(lines: AnalysisSpectrum['lines'], measured: ManualAnalysisPoints, manual: ManualAnalysisPoints,
  saved: AnalysisSnapshotSample['saved_line_positions']): PreviewTurnCenters[] {
  const turns = new Map<number, PreviewTurnCenters>()
  for (const line of lines) {
    const point = manual[line.id] ?? measured[line.id]
    if (point === undefined) continue
    const turn = line.turn_index ?? 0
    let group = turns.get(turn)
    if (!group) {
      // A preview replaces the edited turn, so retain untouched centers from the same frozen sample.
      const positions = Object.fromEntries(Object.entries(saved ?? {}).filter(([, loc]) => loc.turn_index === turn)
        .map(([id, loc]) => [id, loc.point_index]))
      group = { turn_index: turn, positions }
      turns.set(turn, group)
    }
    // The per-sample estimate uses one center per source line, even for interval-specific internal standards.
    const id = line.source_line_id ?? line.id
    group.positions[id] = manual[id] ?? manual[line.id] ?? measured[id] ?? point
  }
  return [...turns.values()]
}

function projectWavelengths(band: AnalysisSpectrum['bands'][number] | undefined,
  reference: AnalysisSpectrum['legacy_reference'], offset: number | undefined) {
  if (!band || !reference || offset === undefined || offset === reference.offset_points) return band?.wavelengths_nm
  const left = ccdLeftStep(band.ccd_index, reference.points_per_ccd, reference.gap_points)
  return band.mean_points.map((_, point) => stepToWavelength(left + point + offset, reference.coefficients))
}

// FmViewSingle/FmDockAwareSam: retain the original two tool rows.
export function AnalysisDesk(p: Props) {
  const { token, run, onToast, onObservationReady, readObservation } = p
  const fixed = useFixedSpectrumView()
  const emptyMenu = useContextMenu<null>()
  const [sample, setSample] = useState(() => run?.samples.find(item => item.acquisition_sample_id === p.initialSampleId)?.position ?? 0), [ccd, setCcd] = useState(0)
  const [turnIndex, setTurnIndex] = useState<number | undefined>()
  const [lineId, setLineId] = useState<string | null>(null), [wave, setWave] = useState('')
  const [data, setData] = useState<AnalysisSpectrum | null>(null)
  const [source, setSource] = useState<SpectrumRecord | null>(null), [task, setTask] = useState<AcquisitionTask | null>(null)
  const [managementTaskIds, setManagementTaskIds] = useState<ReadonlySet<number>>(() => new Set())
  const [methodStandardNames, setMethodStandardNames] = useState<ReadonlySet<string>>(() => new Set())
  const [error, setError] = useState(''), [refresh, setRefresh] = useState(0), [loading, setLoading] = useState(false)
  const [recordLocked, setRecordLocked] = useState(false), [focus, setFocus] = useState<number | null>(null), [picked, setPicked] = useState<number | null>(null)
  const [dialog, setDialog] = useState<'calibration' | 'point' | 'names' | null>(null), [calibration, setCalibration] = useState<CalibrationPreview | null>(null)
  const [preflight, setPreflight] = useState<Partial<MeasurementCalibration>>({})
  const [reviewSample, setReviewSample] = useState(0)
  const [measuredPositions, setMeasuredPositions] = useState<Record<string, number>>({})
  const [manualPositions, setManualPositions] = useState<ManualAnalysisPoints>({})
  const [restoredLines, setRestoredLines] = useState<string[]>([])
  const [positionSample, setPositionSample] = useState(0)
  const [priority, setPriority] = useState(true)
  const [focusRevision, setFocusRevision] = useState(0)
  const [scope, setScope] = useState<'reference' | 'all'>('all'), [mode, setMode] = useState<'measured' | 'stored' | 'theoretical'>('measured')
  const [calibrating, setCalibrating] = useState(false), [printing, setPrinting] = useState(false)
  const generation = useRef(0)
  const shortcuts = useRef<HTMLDivElement>(null)
  const lineSelector = useRef<HTMLSelectElement>(null)
  useButtonShortcuts(shortcuts, !p.reviewOpen, lineSelector)
  const active = run?.samples.find(item => item.position === sample)
  const measuring = run?.status === 'running' || run?.status === 'paused'
  const needsCalibration = run?.status === 'draft'
  const checkpoint = run?.checkpoint?.status === 'pending' ? run.checkpoint : null
  const running = measuring && p.busy && !p.paused
  const navigationLocked = Boolean(checkpoint) || p.busy
  const sampleNavigationLocked = recordLocked || navigationLocked
  const runSources = useMemo(() => new Map(run?.sample_sources?.map(item => [item.id, item])), [run?.sample_sources])
  const optionSources = useMemo(() => new Map(p.sampleSources?.map(item => [item.id, item])), [p.sampleSources])
  const activeTaskSources = useMemo(() => new Map(task?.samples?.map(item => [item.id, item])), [task?.samples])
  const numbering = run?.input_snapshot?.sample_numbering
  const hasValidSampleNumber = numbering ? numbering.entries.some(item => item.name.trim() && item.repeats > 0)
    : Boolean(run?.samples.some(item => item.sample_name.trim()))
  const canLockRecord = Boolean(active && hasValidSampleNumber && !p.busy && !measuring)
  useEffect(() => { setRecordLocked(false) }, [run?.id, hasValidSampleNumber])
  const recordIds = numbering?.source_sample_ids ?? run?.samples.map(item => item.acquisition_sample_id) ?? []
  const qcGroups = numbering ? undefined : run?.quality?.latest_snapshot?.groups
  const qcByPosition = useMemo(() => new Map(qcGroups?.flatMap(group =>
    group.members.map(member => [member.sample_position, group] as const))), [qcGroups])
  const samplePositionById = new Map(run?.samples.map(item => [item.acquisition_sample_id, item.position]))
  const concentrations = useSampleConcentrationRows(id =>
    p.canReadConcentrations && !p.railCollapsed && samplePositionById.has(id))
  const taskIdFor = (id: number) => {
    const position = samplePositionById.get(id)
    return runSources.get(id)?.task_id ?? optionSources.get(id)?.acquisition_task_id ?? activeTaskSources.get(id)?.task_id
      ?? (position === undefined ? undefined : qcByPosition.get(position)?.acquisition_task_id)
      ?? (source?.id === `sample:${id}` ? source.task_id : undefined)
  }
  const roleEvidenceFor = (id: number): SampleRoleEvidence => {
    const taskId = taskIdFor(id)
    const position = samplePositionById.get(id)
    const group = position === undefined ? undefined : qcByPosition.get(position)
    return {
      explicitManagementTask: runSources.get(id)?.management_sample ?? (taskId != null && managementTaskIds.has(taskId)),
      qualityManagementSample: group?.management_sample,
      sourceKind: acquisitionSourceKind(runSources.get(id) ?? optionSources.get(id) ?? activeTaskSources.get(id), group?.sample_kind),
      sampleNumbering: !!numbering,
    }
  }
  const groupNumbers = new Map<number, number>()
  const initialEntries: AnalysisSampleNumber[] = []
  let previousTask: number | undefined
  let validSamples = 0
  for (const item of run?.samples ?? []) {
    const frozenSample = run?.input_snapshot?.samples?.[item.position]
    const frozenPosition = typeof frozenSample === 'object' ? frozenSample.sample_group_position : undefined
    if (numbering && frozenPosition !== undefined) {
      groupNumbers.set(item.position, numbering.entries.slice(0, frozenPosition + 1).filter(entry => entry.repeats > 0).length)
      continue
    }
    const taskId = taskIdFor(item.acquisition_sample_id)
    const previous = initialEntries[initialEntries.length - 1]
    if (taskId !== undefined && taskId === previousTask && item.sample_name && previous?.name === item.sample_name) previous.repeats++
    else {
      initialEntries.push({ name: item.sample_name, repeats: item.sample_name ? 1 : 0 })
      if (item.sample_name) validSamples++
    }
    previousTask = taskId
    groupNumbers.set(item.position, validSamples)
  }
  const inputNames = () => {
    p.onRequestSampleNames()
    setDialog('names')
  }
  const management = useSampleManagement(run?.samples.map(item => ({
    id: item.acquisition_sample_id, name: analysisSampleLabel(run, item.position)
  })) ?? [], active?.acquisition_sample_id ?? null,
    !run || sampleNavigationLocked || measuring || p.switchingRun || p.reviewOpen || !!dialog,
    p.onManageSamples, onToast, run?.id, async () => (await api.analysisOptions(token)).samples)
  const namesDisabled = !run || !p.canExecute || p.busy || measuring
  useEffect(() => {
    let live = true
    setMethodStandardNames(new Set())
    if (run && p.canReadMethods) void api.methodLines(token, run.method_id, run.method_version)
      .then(({ lines }) => { if (live) setMethodStandardNames(extractMethodStandardNames(lines)) })
      .catch(() => {})
    return () => { live = false }
  }, [token, run?.method_id, run?.method_version, p.canReadMethods])
  // Reopening a paused run must restore the exact sample and line even before options load.
  const observed = checkpoint ?? (p.followSample && measuring ? latestMeasurementResult(run.line_results) : undefined)
  useLayoutEffect(() => {
    if (!observed) return
    if (sample !== observed.sample_position || lineId !== observed.line_id) setData(null)
    setSample(observed.sample_position)
    setLineId(observed.line_id)
    setWave('')
    if (sample === observed.sample_position && lineId === observed.line_id) {
      setFocus(checkpoint?.automatic_position ?? latestMeasurementResult(run?.line_results ?? [])?.peak_position ?? null)
      setFocusRevision(value => value + 1)
    }
  }, [observed?.sample_position, observed?.line_id, observed?.id])
  const viewLinePosition = (line: AnalysisSpectrum['lines'][number]) => {
    if (checkpoint?.sample_position === sample && checkpoint.line_id === line.id)
      return p.adjustedPosition ?? checkpoint.automatic_position
    if (positionSample === sample && manualPositions[line.id] !== undefined) return manualPositions[line.id]
    if (positionSample === sample && measuredPositions[line.id] !== undefined) return measuredPositions[line.id]
    if (positionSample === sample && restoredLines.includes(line.id)) return line.point
    return run?.line_results.find(item => item.sample_position === sample && item.line_id === line.id)?.peak_position ?? line.point
  }
  const focusLoadedLine = useEffectEvent((line: AnalysisSpectrum['lines'][number]) => setFocus(viewLinePosition(line)))
  useEffect(() => {
    const ticket = ++generation.current
    setData(null); setError(''); setFocus(null); setPicked(null); setDialog(null)
    if (!run || !active) return
    setLoading(true)
    void readObservation(run.id, sample, lineId).then(next => {
      if (ticket !== generation.current) return
      setData(next)
      const line = next.lines.find(item => item.id === lineId)
      setTurnIndex(line?.turn_index ?? next.bands[0]?.turn_index)
      setCcd(current => line?.ccd_index ?? (next.bands.some(band => band.ccd_index === current) ? current : next.bands[0]?.ccd_index ?? 0))
      if (line) focusLoadedLine(line)
    }).catch(failure => { if (ticket === generation.current) {
      setError(failure instanceof Error ? failure.message : '谱图读取失败')
      if (lineId) onObservationReady(sample, lineId, true)
    } })
      .finally(() => { if (ticket === generation.current) setLoading(false) })
    return () => { generation.current++ }
  }, [token, run?.id, active?.id, sample, lineId, refresh, p.revision, onObservationReady, readObservation])
  useEffect(() => {
    if (!data || !lineId || data.selected_line_id !== lineId || data.acquisition_sample_id !== active?.acquisition_sample_id) return
    onObservationReady(sample, lineId)
  }, [data, lineId, active?.acquisition_sample_id, sample, observed?.id, onObservationReady])
  // F9 后谱线显示跟随实际测量结果。保存校正波长仍由后端读取独立的校线回执。
  useLayoutEffect(() => {
    setCalibration(null); setPreflight({}); setPositionSample(sample); setMeasuredPositions({}); setManualPositions({}); setRestoredLines([])
  }, [token, run?.id, sample, refresh, p.revision, needsCalibration])
  // A new line on the same detector does not change the acquisition metadata.
  // Keep the last slot during the brief gap between verified spectra.
  const [metadata, setMetadata] = useState<{ sample: number; slot: number } | null>(null)
  useEffect(() => {
    if (data && data.acquisition_sample_id === active?.acquisition_sample_id) {
      const slot = data.bands.findIndex(item => item.ccd_index === ccd && item.turn_index === turnIndex)
      setMetadata({ sample: data.acquisition_sample_id, slot })
    }
  }, [data, active?.acquisition_sample_id, ccd, turnIndex])
  const metadataSlot = metadata && metadata.sample === active?.acquisition_sample_id ? metadata.slot : -1
  useEffect(() => {
    let live = true
    setSource(null); setTask(null)
    if (!active || metadataSlot < 0) return
    void api.spectrum(token, `sample:${active.acquisition_sample_id}`, { ccd: metadataSlot, detail: 'summary', metadataOnly: true }).then(record => {
      if (!live) return
      setSource(record)
      if (record.task_id) void api.acquisitionTask(token, record.task_id).then(next => {
        if (!live) return
        setTask(next)
        if (next.excitation_condition.management_sample === true) {
          setManagementTaskIds(ids => ids.has(next.id) ? ids : new Set([...ids, next.id]))
        }
      }).catch(() => {})
    }).catch(() => {}) // Metadata is optional; intensities always come from the verified analysis snapshot.
    return () => { live = false }
  }, [token, run?.id, active?.acquisition_sample_id, metadataSlot, refresh, p.revision])
  const bandPosition = data?.bands.findIndex(item => item.ccd_index === ccd && item.turn_index === turnIndex) ?? -1
  const observation = useAnalysisExposure(token, run?.id, sample, lineId, bandPosition, data)
  const band = observation.band
  const reference = data?.legacy_reference
  const localReference = reference && positionSample === sample ? manualPositions[reference.line_id]
    ?? measuredPositions[reference.line_id] : undefined
  const referenceOffset = localReference == null || !reference ? undefined : reference.theoretical_point - localReference
  const wavelengths = useMemo(() => projectWavelengths(band, reference, referenceOffset), [band, reference, referenceOffset])
  const pointDetails = run && active && bandPosition >= 0 && observation.count > 0 ? {
    token, recordId: `sample:${active.acquisition_sample_id}`, ccd, onToast, canOutput: p.canPrint,
    analysis: { runId: run.id, samplePosition: sample, bandPosition }, referenceOffsetPoints: referenceOffset,
  } : undefined
  const bandLabel = band?.angle_deg !== undefined ? `${band.angle_deg}° · CCD ${ccd + 1}` : `CCD ${ccd + 1}`
  const points = band?.mean_points ?? []
  const chooseSample = (position: number) => { if (!sampleNavigationLocked) { setSample(position); if (!priority) setLineId(null); setWave('') } }
  const locate = () => {
    const value = Number(wave), calibrated = wavelengths?.flatMap((wavelength_nm, point_index) => wavelength_nm == null ? [] : [{ wavelength_nm, point_index }]) ?? []
    if (!wave.trim() || !Number.isFinite(value) || !calibrated.length || value < Math.min(...calibrated.map(item => item.wavelength_nm)) || value > Math.max(...calibrated.map(item => item.wavelength_nm)))
      return onToast('请输入当前 CCD 已标定范围内的有效波长')
    const nearest = calibrated.reduce((best, item) => Math.abs(item.wavelength_nm - value) < Math.abs(best.wavelength_nm - value) ? item : best)
    setFocus(nearest.point_index); setPicked(nearest.point_index)
  }
  const referenceKey = preflight.sample_position === sample ? preflight.reference_source_key : undefined
  const linesKey = preflight.sample_position === sample ? preflight.lines_source_key : undefined
  const referenceSearchPoints = preflight.sample_position === sample ? preflight.reference_search_points : undefined
  const confirmed = preflight.manual_points ?? {}
  const isConfirmed = (row: CalibrationPreview['positions'][number]) =>
    row.confirmation_required && confirmed[row.line_id] === row.measured_point
  const calibrationIssue = calibration?.positions.find(row => row.issue && !isConfirmed(row))
  const calibrationNotices = needsCalibration && !linesKey ? calibration?.spectral_notices : undefined
  const confirmable = Boolean(needsCalibration && p.canExecute && referenceKey && scope === 'all'
    && calibration?.positions.every(row => row.found && !row.offset_points && (!row.issue || row.confirmation_required)))
  const confirmPosition = (row: CalibrationPreview['positions'][number]) => {
    if (!confirmable || !calibration || !row.confirmation_required || reviewSample !== sample) return
    const accepted = { ...confirmed, [row.line_id]: row.measured_point }
    const complete = calibration.positions.every(item => !item.confirmation_required
      || accepted[item.line_id] === item.measured_point)
    setPreflight(current => ({ ...current, manual_points: accepted,
      lines_source_key: complete ? calibration.source_key : undefined }))
  }
  const correctionRequired = calibrationIssue
    ? `${calibrationIssue.element} ${calibrationIssue.theoretical_wavelength_nm.toFixed(4)} nm · ${calibrationIssue.issue}`
      + (calibrationIssue.confirmation_required ? (confirmable ? '，请在「校线结果」核对峰位' : '，请先完成校线') : '')
    : !referenceKey ? '请先校参考线（F5）' : !linesKey ? '请先校正谱线（F6）' : ''
  const unnamedSamples = run?.samples.some(item => !item.sample_name.trim())
  const startBlock = !p.canExecute ? '当前账户没有测量权限'
    : unnamedSamples ? '请录入样品编号'
      : !needsCalibration ? ''
        : loading ? '正在读取谱图…'
          : error ? '请重新读取谱图' : correctionRequired
  const correct = async (nextScope: 'reference' | 'all') => {
    if (!run || !data || data.sample_position !== sample || loading || calibrating) return
    const ticket = generation.current
    const passes = needsCalibration ? (nextScope === 'reference' ? 1 : Math.min((preflight.passes ?? 0) + 1, 64)) : undefined
    const centers = Object.fromEntries(lines
      .filter(line => nextScope === 'all' || line.line_type === 'baseline')
      .map(line => [line.id, Math.round(viewLinePosition(line))]))
    const searchPoints = Object.keys(centers).length ? centers : undefined
    setCalibrating(true)
    setCalibration(null)
    if (needsCalibration) setPreflight(nextScope === 'reference' ? {} : {
      sample_position: sample, reference_source_key: referenceKey, reference_search_points: referenceSearchPoints,
      passes: preflight.passes,
    })
    try {
      const next = await previewDailyCalibration(token, run.id, sample, nextScope, passes, searchPoints)
      if (ticket === generation.current) {
        const positions = next.positions.filter(row => row.found && (!row.issue || row.confirmation_required))
        const issue = next.positions.find(row => row.issue)
        setScope(nextScope)
        setCalibration(next)
        setReviewSample(sample)
        if (needsCalibration) {
          if (nextScope === 'reference' && next.measurement_ready) {
            setPreflight({ sample_position: sample, reference_source_key: next.source_key, reference_search_points: searchPoints })
          } else if (nextScope === 'all' && referenceKey) {
            setPreflight({ sample_position: sample, reference_source_key: referenceKey, passes,
              reference_search_points: referenceSearchPoints, lines_search_points: searchPoints,
              lines_source_key: next.measurement_ready ? next.source_key : undefined })
          }
        }
        if (!positions.length) return onToast(issue ? `${issue.element} · ${issue.issue}，保留原位置`
          : next.positions.length ? '未找到有效峰，原位置保持' : '当前方法未启用参考线，请校正其余谱线')
        const referenceLine = nextScope === 'reference' && lines.find(line => line.id === positions[0].line_id)
        const shifted = referenceLine ? shiftedReferencePeers(referenceLine, positions[0].measured_point - centers[referenceLine.id]) : {}
        setMeasuredPositions(current => ({ ...current, ...shifted, ...Object.fromEntries(positions.map(row => [row.line_id, row.measured_point])) }))
        const correctedIds = new Set(positions.map(row => row.line_id))
        setManualPositions(current => Object.fromEntries(Object.entries(current)
          .filter(([id]) => !correctedIds.has(id)).map(([id, point]) => [id, shifted[id] ?? point])))
        setRestoredLines(current => current.filter(id => !correctedIds.has(id) && shifted[id] === undefined))
        const position = nextScope === 'reference' || !lineId ? positions[0] : positions.find(row => row.line_id === lineId)
        if (position) {
          setCcd(position.ccd_index); setTurnIndex(position.turn_index); setFocus(position.measured_point); setPicked(position.measured_point)
        }
        const missed = next.positions.length - positions.length
        onToast(issue ? `${issue.element} · ${issue.issue}` + (issue.confirmation_required ? '，请核对峰位' : '，保留原位置')
          : nextScope === 'reference' ? '参考线已校正' : missed
          ? `已校正 ${positions.length} 条谱线，${missed} 条未找到有效峰，保留原位置`
          : needsCalibration && !next.measurement_ready ? '谱线仍有偏移，请再次校正（F6）' : '谱线已校正')
      }
    }
    catch (failure) { if (ticket === generation.current) onToast(failure instanceof Error ? failure.message : '校线预览失败') }
    finally { setCalibrating(false) }
  }
  const saveCalibration = async (saveMode = mode, saveScope = scope, measuredIds?: string[]) => {
    const currentPoints = saveMode === 'measured' && positionSample === sample ? Object.fromEntries(
      Object.entries({ ...measuredPositions, ...manualPositions }).filter(([id]) =>
        (!measuredIds || measuredIds.includes(id)) && (saveScope === 'all'
          || lines.some(line => line.id === id && line.line_type === 'baseline')))
    ) : {}
    const positionsToSave = Object.keys(currentPoints).length ? currentPoints : undefined
    if (!run || !p.canSaveMethod || calibrating || navigationLocked) return
    if (saveMode === 'measured') {
      if (!positionsToSave || (!measuredIds && (!calibration?.save_allowed
          || calibration.positions.some(row => currentPoints[row.line_id] !== row.measured_point)))) {
        return onToast('当前点位已变化，请重新校线后再保存')
      }
    } else if (!calibration) return
    const ticket = generation.current
    setCalibrating(true)
    try {
      const passes = needsCalibration ? (saveScope === 'reference' ? 1 : preflight.passes) : undefined
      const next = await saveDailyCalibration(token, run.id, sample, saveMode, saveScope, measuredIds, passes, positionsToSave)
      if (ticket === generation.current) onToast(`位置已保存为方法草稿 v${next.latest_version}，请在方法页审核并保存`)
    } catch (failure) { if (ticket === generation.current) onToast(failure instanceof Error ? failure.message : '位置保存失败') }
    finally { setCalibrating(false) }
  }
  const lines = data?.lines ?? []
  const lineChoices = displayLines(lines)
  const chooseLine = (line: AnalysisSpectrum['lines'][number], position = viewLinePosition(line)) => {
    setLineId(line.id); setWave(''); setFocus(position); setFocusRevision(value => value + 1)
  }
  const canAdjust = Boolean(checkpoint && !p.busy && p.canIntervene && p.canExecute && !loading && !error
    && checkpoint.sample_position === sample && checkpoint.line_id === lineId && data?.selected_line_id === lineId)
  const canMoveLine = Boolean(data && run && !loading && !calibrating && !dialog
    && ((!navigationLocked && !measuring) || canAdjust))
  // The detector search range is narrower than the surrounding preview spectrum.
  const search = checkpoint?.candidate.intermediates.search as { window_start?: number; window_end?: number } | undefined
  const minPoint = search?.window_start ?? checkpoint?.automatic_position ?? 0
  const maxPoint = search?.window_end ?? checkpoint?.automatic_position ?? 0
  const adjustPeak = (target: number) => {
    if (!checkpoint || !canAdjust) return
    const point = Math.max(minPoint, Math.min(maxPoint, Math.round(target)))
    if (point === (p.adjustedPosition ?? checkpoint.automatic_position)) return
    p.onAdjust(point)
    setFocus(point)
    setFocusRevision(value => value + 1)
  }
  const shiftedPoint = (line: AnalysisSpectrum['lines'][number], delta: number) => {
    const lineBand = data?.bands.find(item => item.ccd_index === line.ccd_index && (item.turn_index ?? 0) === (line.turn_index ?? 0))
    const point = Math.round(viewLinePosition(line)) + delta
    if (checkpoint && (line.id !== checkpoint.line_id || point < minPoint || point > maxPoint)) return null
    return lineBand && point >= 0 && point < lineBand.mean_points.length ? point : null
  }
  const shiftedReferencePeers = (line: AnalysisSpectrum['lines'][number], delta: number): ManualAnalysisPoints => {
    if (!delta || line.line_type !== 'baseline') return {}
    return Object.fromEntries(lines.flatMap(peer => {
      if (peer.id === line.id || (peer.turn_index ?? 0) !== (line.turn_index ?? 0)) return []
      const shifted = shiftedPoint(peer, delta)
      return shifted === null ? [] : [[peer.id, shifted]]
    }))
  }
  const moveLine = (line: AnalysisSpectrum['lines'][number], direction: -1 | 1) => {
    if (!canMoveLine) return
    const point = shiftedPoint(line, direction)
    if (point === null) return
    if (checkpoint) return adjustPeak(point)
    setCalibration(null)
    setPreflight(line.line_type === 'baseline' ? {} : {
      sample_position: sample, reference_source_key: referenceKey, reference_search_points: referenceSearchPoints,
    })
    setManualPositions(current => ({ ...current, [line.id]: point, ...shiftedReferencePeers(line, direction) }))
    chooseLine(line, point)
  }
  useEffect(() => {
    if (!canMoveLine || !lineId) return
    const handle = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.altKey || event.shiftKey || event.metaKey
        || (event.target !== lineSelector.current && event.target instanceof Element && event.target.closest('input,select,textarea,[contenteditable],[role="menu"]'))
        || document.querySelector('dialog[open], [aria-modal="true"]')) return
      if (event.key === 'Escape' && !event.ctrlKey && canAdjust && checkpoint) {
        event.preventDefault()
        return adjustPeak(checkpoint.automatic_position)
      }
      if (!event.ctrlKey || !['ArrowLeft', 'ArrowRight'].includes(event.key)) return
      const line = lines.find(item => item.id === lineId)
      if (!line) return
      event.preventDefault()
      moveLine(line, event.key === 'ArrowLeft' ? -1 : 1)
    }
    window.addEventListener('keydown', handle)
    return () => window.removeEventListener('keydown', handle)
  })
  const markers: SpectrumPlotMarker[] = lines.filter(line => line.ccd_index === ccd && (line.turn_index ?? 0) === (turnIndex ?? 0))
    .map(line => {
      const movable = canAdjust && line.id === checkpoint?.line_id
      const label = `${line.element} ${line.wavelength_nm.toFixed(4)} nm`
      return { key: line.id, kind: 'located', position: viewLinePosition(line) + 1,
        label: movable ? `${label} · 拖动或 Ctrl + ← / → 微调（${minPoint + 1}–${maxPoint + 1}），Esc 还原，空格继续` : label,
        selected: line.id === lineId,
        move: movable ? position => adjustPeak(position - 1) : undefined,
        select: navigationLocked ? undefined : () => chooseLine(line) }
    })
  // Several exposure intervals can share a peak. Paint the draggable dot on top.
  if (canAdjust) markers.sort((a, b) => Number(a.selected) - Number(b.selected))
  const lineMenu = (id: string) => {
    const line = lines.find(item => item.id === id)
    if (!line) return undefined
    if (canAdjust && checkpoint && id === checkpoint.line_id) return [[
      { label: '移向短波', disabled: shiftedPoint(line, -1) === null, run: () => moveLine(line, -1) },
      { label: '移向长波', disabled: shiftedPoint(line, 1) === null, run: () => moveLine(line, 1) },
      { label: '还原自动峰位', disabled: viewLinePosition(line) === checkpoint.automatic_position,
        run: () => adjustPeak(checkpoint.automatic_position) },
    ]]
    const measuredIds = [...new Set([...Object.keys(measuredPositions), ...Object.keys(manualPositions)])]
    return spectralLineMenuGroups(navigationLocked ? [line] : lineChoices, line, chooseLine,
      { label: '优先显示', checked: priority, run: () => setPriority(value => !value) }, [
        { label: '移向短波', disabled: !canMoveLine || shiftedPoint(line, -1) === null, run: () => moveLine(line, -1) },
        { label: '移向长波', disabled: !canMoveLine || shiftedPoint(line, 1) === null, run: () => moveLine(line, 1) },
      ], [
        { label: '还原实际位置', disabled: navigationLocked || calibrating, run: () => {
          setCalibration(null)
          const baseline = line.line_type === 'baseline'
          setPreflight(baseline ? {} : { sample_position: sample, reference_source_key: referenceKey, reference_search_points: referenceSearchPoints })
          const peers = shiftedReferencePeers(line, Math.round(line.point) - Math.round(viewLinePosition(line)))
          setMeasuredPositions(current => ({ ...Object.fromEntries(Object.entries(current).filter(([key]) => key !== id)), ...peers }))
          setManualPositions(current => Object.fromEntries(Object.entries(current).filter(([key]) => key !== id)
            .map(([key, point]) => [key, peers[key] ?? point])))
          setRestoredLines(current => current.includes(id) ? current : [...current, id])
          chooseLine(line, line.point)
        } },
        { label: '还原全部位置', disabled: navigationLocked || calibrating, run: () => {
          setCalibration(null)
          setPreflight({})
          setMeasuredPositions({}); setManualPositions({}); setRestoredLines(lines.map(item => item.id)); chooseLine(line, line.point)
        } },
        { label: '保存全部位置', disabled: !p.canSaveMethod || navigationLocked || calibrating || !measuredIds.length || Boolean(calibrationIssue),
          run: () => void saveCalibration('measured', 'all', measuredIds) }
      ])
  }
  const print = async (range: SpectrumViewRange) => {
    if (!run || !active || !points.length || !p.canPrint || printing) return
    return runPageAction(onToast, '打印失败', async () => {
      const blob = await printAnalysisSpectrum(token, run.id, sample, { ccd, band_position: bandPosition, line_id: lineId,
        exposure_start: observation.interval?.[0], exposure_end: observation.interval?.[1],
        x_min: range.xMin, x_max: range.xMax, y_min: range.yMin, y_max: range.yMax })
      const path = await saveFile(blob, `样品分析-${active.sample_name}-CCD${ccd + 1}.pdf`)
      onToast(path ? `谱图 PDF 已保存：${path}` : '已取消保存')
    }, undefined, { setBusy: setPrinting })
  }
  const analysisMenu: MenuGroup[] = [[
    { label: '选择谱图', disabled: !p.canExecute || p.busy || run?.status === 'running' || run?.status === 'paused', run: p.onPrepare },
    ...(p.onReview ? [{ label: '曲线与分析结果', disabled: p.busy, run: p.onReview }] : []),
    ...(p.onViewMerges ? [{ label: '合并记录', disabled: p.busy, run: p.onViewMerges }] : []),
    ...(p.onReport ? [{ label: '打印报告', disabled: p.busy, run: p.onReport }] : []),
    { label: '重新读取谱图', disabled: p.busy, run: () => setRefresh(value => value + 1) },
    ...(p.railCollapsed ? [{ label: '显示样品列表', run: p.onShowRail }] : [])
  ], [
    { label: '校线结果', disabled: !calibration, run: () => setDialog('calibration') },
    ...(band ? [{ label: '点位明细', disabled: picked == null, run: () => setDialog('point') }] : [])
  ]]
  const extras = [
    ...(p.information ? [{ label: '展开信息记录', checked: p.information.expanded, run: () => p.information?.setExpanded(!p.information.expanded) }] : []),
    { label: '分析操作', children: analysisMenu }
  ]
  const continuing = measuring && !running
  const startLabel = continuing ? '继续测量' : '开始测量'
  const snapshotSamples = run?.input_snapshot?.samples ?? []
  const current = snapshotSamples[sample]
  const centers = useMemo(() => data && !measuring && positionSample === sample && data.run_id === run?.id
    && data.acquisition_sample_id === active?.acquisition_sample_id
    ? previewCenters(data.lines, measuredPositions, manualPositions, typeof current === 'object' ? current.saved_line_positions : undefined)
    : undefined, [data, measuring, positionSample, sample, run?.id, active?.acquisition_sample_id, measuredPositions, manualPositions, current])
  const captureCount = snapshotSamples.filter(item => typeof item === 'object' && item.saved_line_positions).length
  const reviewed = snapshotSamples[reviewSample]
  const saved = typeof reviewed === 'object' ? reviewed.saved_line_positions : undefined
  const measurementStatus = checkpoint && !p.canIntervene ? '测量已暂停，需要慢进人工干预权限'
    : needsCalibration && p.canExecute ? startBlock || (captureCount
      ? `${captureCount} 条记录已保存寻峰中心。当前记录按本次校线中心寻峰，其他记录优先按各自保存的中心寻峰。`
      : '') : ''
  return <LegacyViewingDesk>
    <div ref={shortcuts} className="legacy-view-top analysis-desk-top" role="toolbar" aria-label="样品分析工具">
      <div className="spectroscopy-line-bar" aria-label="谱线与曝光区间">
        <label><span>选择谱线:</span><select ref={lineSelector} aria-label="选择分析谱线" value={lineId ?? ''} disabled={!data?.lines.length || navigationLocked} onChange={event => { setLineId(event.target.value || null); setWave('') }}>
          {lineChoices.map(line => <option key={line.id} value={line.id}>
            {`${line.element} ${line.wavelength_nm.toFixed(4)}${line.exposure_interval ? ' ' + intervalLabel(line.exposure_interval) : ''}`}
          </option>)}
          <option value="" aria-label="取消选择" />
        </select></label>
        <label><span>定位谱线:</span><input aria-label="定位分析谱线" value={wave} disabled={!points.length || navigationLocked} onChange={event => setWave(event.target.value)} onKeyDown={event => { if (event.key === 'Enter') { event.preventDefault(); locate() } }} /></label>
        {observation.count > 0 && <AnalysisExposureControls key={`${sample}:${bandPosition}:${lineId}:${refresh}`}
          count={observation.count} interval={observation.interval ?? data?.exposure_interval} busy={observation.busy} disabled={navigationLocked}
          onApply={observation.apply} onReset={observation.reset} />}
      </div>
      <span className="legacy-toolbar-separator" />
      <SpectroscopyToolButton icon="sample-input" label="录入样品编号" disabled={namesDisabled} onClick={inputNames} />
      <SpectroscopyToolButton icon="reference-correction" label="校参考线" aria-keyshortcuts="F5"
        disabled={!points.length || !!checkpoint || p.busy || calibrating} onClick={() => void correct('reference')} />
      <SpectroscopyToolButton icon="line-correction" label="校正谱线" aria-keyshortcuts="F6"
        disabled={!points.length || !!checkpoint || p.busy || calibrating} onClick={() => void correct('all')} />
      <SpectroscopyToolButton icon="measure" label={startLabel} aria-description={startBlock || undefined}
        aria-keyshortcuts={continuing ? 'F9 Space' : 'F9'} disabled={p.busy || calibrating || (!needsCalibration && !measuring)
          || Boolean(checkpoint ? !canAdjust : startBlock)}
        onClick={() => p.onStart(referenceKey && linesKey && preflight.passes
          ? { sample_position: sample, reference_source_key: referenceKey, lines_source_key: linesKey, passes: preflight.passes,
            reference_search_points: referenceSearchPoints, lines_search_points: preflight.lines_search_points,
            ...(Object.keys(manualPositions).length || preflight.manual_points
              ? { manual_points: { ...manualPositions, ...confirmed } } : {}) } : undefined)} />
      <SpectroscopyToolButton icon="pause" label="暂停测量" aria-keyshortcuts={running ? 'Space' : undefined}
        disabled={!p.canExecute || !running} onClick={p.onPause} />
      <span className="legacy-toolbar-separator" />
      <SpectroscopyToolButton icon="close" label={run && ['running', 'paused'].includes(run.status) ? '停止测量并关闭' : '关闭样品分析'} disabled={!p.switchingRun && (!run || (p.busy && !running))} onClick={p.onClose} />
    </div>
    {measurementStatus && <div className="analysis-measurement-status" role="status">
      {measurementStatus}
      {Boolean(calibrationNotices?.length) && <button type="button" className="calibration-notice-link"
        onClick={() => setDialog('calibration')}>查看光谱提示（{calibrationNotices?.length}）</button>}
    </div>}
    <div className={`legacy-view-body analysis-desk-body${p.railCollapsed ? ' left-hidden' : ''}`}>
      {!p.railCollapsed && <aside className="legacy-view-rail analysis-sample-rail">
        <header><h2>{source?.storage_mode === 'full_interval' ? '全时样品' : '均值样品'}</h2>{management.button}<button aria-label="隐藏样品列表" onClick={p.onHideRail}>×</button></header>
        <div className="legacy-record-toolbar" role="toolbar" aria-label="分析样品列表操作">
          <SpectroscopyToolButton icon="sample-list-input" label="录入列表样品编号" disabled={namesDisabled} onClick={inputNames} />
          <SpectroscopyToolButton icon="sample-list-clear" label="清除样品编号" disabled={namesDisabled || !run?.samples.some(item => item.sample_name)}
            onClick={() => { if (run) void p.onSaveSampleNames(recordIds, null) }} />
          <SpectroscopyToolButton icon={recordLocked ? 'record-unlock' : 'record-lock'} label={recordLocked ? '解锁谱带记录' : '锁定谱带记录'} aria-pressed={recordLocked} disabled={!canLockRecord} onClick={() => setRecordLocked(value => !value)} />
        </div>
        <div className="legacy-view-table-wrap" ref={concentrations.list}><table className="legacy-view-table"><colgroup><col style={{ width: 18 }} /><col style={{ width: 46 }} /><col /><col style={{ width: 40 }} /></colgroup>
          <thead><tr><th className="row-indicator" /><th>记录号</th><th>样品编号</th><th>含量</th></tr></thead>
          <tbody>{run?.samples.map(item => {
            const id = item.acquisition_sample_id
            const label = analysisSampleLabel(run, item.position)
            const role = resolveSampleSemanticRole({ name: item.sample_name, methodStandardNames, ...roleEvidenceFor(id) })
            const number = item.sample_name ? groupNumbers.get(item.position) : '?'
            const title = [label, `样品序号 ${number}`, role !== 'neutral' && sampleRoleLabels[role]].filter(Boolean).join(' · ')
            return <Fragment key={item.id}>
              <tr {...management.rowProps(id)} aria-selected={sample === item.position} data-sample-role={role} onClick={() => chooseSample(item.position)}>
                <td className="row-indicator">{sample === item.position && <RowSelectionArrow />}</td><td>{item.position + 1}</td>
                <td><button disabled={sampleNavigationLocked} title={title}>
                  <SampleNumber notice={item.compensation_notice}>{label}</SampleNumber></button></td>
                <td className="spectrum-concentration-toggle">{p.canReadConcentrations && concentrations.toggle(id, item.position + 1)}</td>
              </tr>
              {concentrations.detail(id, <CompletedSampleConcentrations key={`${id}:${refresh}:${p.revision}`} token={token} name={label}
                centers={active?.acquisition_sample_id === id ? centers : undefined}
                sample={{ id, task_id: taskIdFor(id), method_version_id: run.method_version_id }} />)}
            </Fragment>
          })}</tbody>
        </table></div>
        <div className="legacy-view-footer">{formatSpectrumTime(source?.measure_time, source?.kind) || '测量时间未记录'}</div>
      </aside>}
      <section className="legacy-view-center analysis-desk-spectrum" aria-label="分析完整谱图" tabIndex={points.length ? undefined : 0}
        onContextMenu={event => { if (!points.length) emptyMenu.open(event, null) }}>
        {!points.length && emptyMenu.target && <ContextMenu target={emptyMenu.target} close={emptyMenu.close} label="样品分析操作" groups={analysisMenu} />}
        {error && <div role="alert" className="analysis-desk-error">{error}<button onClick={() => setRefresh(value => value + 1)}>重新读取谱图</button></div>}
        {observation.error && <p role="alert" className="analysis-desk-error">{observation.error}</p>}
        <CompensationNotice notice={active?.compensation_notice ??
          (data?.acquisition_sample_id === active?.acquisition_sample_id ? data?.compensation_notice : undefined)} />
        <SpectrumInspector key={`${run?.id}:${sample}:${bandPosition}:${lineId}:${refresh}:${observation.interval?.join('-') ?? ''}`} fitPlot iconToolbar panOnStripOnly
          legacyTitle={`记录号：[${sample + 1}]  样品编号：[${analysisSampleLabel(run, sample)}]  ${bandLabel}${observation.interval ? `  临时曝光：[${observation.interval.join('-')}]` : ''}`}
          points={points} pointOrigin={1} ccdIndex={ccd} wavelengths={wavelengths} label={`分析样品 ${active?.sample_name ?? ''} CCD ${ccd + 1}`}
          focusPoint={focus} focusRevision={focusRevision} markers={markers} onPick={setPicked} onPrint={range => void print(range)}
          context={{ fixed, scope: `${run?.id}:${turnIndex}:${ccd}`, extras: () => extras, lineMenu, pointDetails,
            record: `${run?.id}:${sample}`, followingLine: Boolean(lineId) }}
          printDisabledReason={!p.canPrint ? '需要分析打印权限' : printing || observation.busy ? '正在准备谱图' : undefined}
          physicalScale={task ? { pointWidthUm: task.layout.point_width_um, screenWidthMm: task.profile.screen_width_mm, screenResolutionPx: task.profile.screen_resolution_px } : undefined}
          ccdNavigation={{ current: bandPosition, indices: navigationLocked ? [bandPosition] : data?.bands.map((_, index) => index) ?? [],
            labels: Object.fromEntries(data?.bands.map((item, index) => [index, `${item.angle_deg === undefined ? '' : `${item.angle_deg}° · `}CCD ${item.ccd_index + 1}`]) ?? []),
            choose: value => { const next = data?.bands[value]; if (next) { setCcd(next.ccd_index); setTurnIndex(next.turn_index) }; setFocus(null); setPicked(null); setWave('') } }}
          bandNavigation={{ previous: () => chooseSample(sample - 1), next: () => chooseSample(sample + 1), canPrevious: !sampleNavigationLocked && sample > 0,
            canNext: !sampleNavigationLocked && Boolean(run && sample < run.samples.length - 1) }}
          emptyText={loading ? '正在读取分析谱图…' : error ? '谱图读取失败，请重试' : '请选择谱图或打开样品文件'} />
      </section>
    </div>
    {dialog === 'names' && run && (p.sampleNamesOptionsStatus
      ? <ViewerDialog width={400} title="输入样号" onClose={() => setDialog(null)}>{p.sampleNamesOptionsStatus}</ViewerDialog>
      : <AnalysisSampleNamesDialog token={token}
          initialEntries={numbering?.entries ?? (validSamples ? initialEntries : [])} repeatDefaults={p.repeatDefaults}
          methodStandardNames={methodStandardNames} bandEvidence={recordIds.map(roleEvidenceFor)}
          capacity={recordIds.length} busy={namesDisabled} onSave={entries => p.onSaveSampleNames(recordIds, entries)}
          onClose={() => setDialog(null)} />)}
    {dialog === 'calibration' && calibration && <ViewerDialog width={observation.count > 0 ? 940 : 870} title={scope === 'reference' ? '校参考线' : '校正谱线'} onClose={() => setDialog(null)}>
      {calibrating && <p role="status">正在处理谱线位置…</p>}
      {calibrationNotices && <div className="calculation-spectral-notices">
        <SpectralNoticeList notices={calibrationNotices} />
      </div>}
      <div className="viewer-dialog-fields">
        <label>位置来源<select value={mode} onChange={event => setMode(event.target.value as typeof mode)}><option value="measured">本次实测位置</option><option value="stored">还原原方法保存位置</option><option value="theoretical">复位理论位置</option></select></label>
        {needsCalibration && scope === 'all' && <label>测量点位核对<select value={reviewSample} onChange={event => setReviewSample(Number(event.target.value))}>
          {run?.samples.map(item => <option key={item.position} value={item.position}>
            {item.position + 1} · {item.sample_name}{item.position === sample ? '（本次校线）' : ''}
          </option>)}
        </select></label>}
      </div>
      {calibration && <div className="table-scroll dialog-scroll-region" role="region" aria-label="校线结果列表" tabIndex={0}>
        <table><thead><tr><th>谱线</th>{observation.count > 0 && <th>区间</th>}
          <th>理论 (nm)</th><th>原保存 (nm)</th><th>校线 (nm)</th><th>偏移（点）</th><th>寻峰</th><th>寻峰中心</th></tr></thead><tbody>
          {calibration.positions.filter(row => scope === 'all' || row.line_type === 'baseline').map(row => {
            const capture = saved?.[row.source_line_id ?? row.line_id]
            const capturePoint = capture?.ccd_index === row.ccd_index && capture.turn_index === (row.turn_index ?? 0)
              ? capture.point_index : undefined
            const source = reviewSample === sample ? (!row.found || (row.issue && !isConfirmed(row))
              ? '待核对' : `校线点 ${row.measured_point + 1}`)
              : capturePoint !== undefined ? `摄谱保存点 ${capturePoint + 1}` : run?.calculation_profile === 'legacy_2_0_2'
                && reviewSample !== sample - 1 && reviewSample !== sample + 1 ? '沿用前样峰位寻峰'
                : `自动寻峰（起点 ${row.measured_point + 1}）`
            return <tr key={row.line_id}>
            <td>{row.element}</td>
            {observation.count > 0 && <td>{intervalLabel(lines.find(line => line.id === row.line_id)?.exposure_interval)}</td>}
            <td>{row.theoretical_wavelength_nm.toFixed(5)}</td><td>{row.stored_wavelength_nm.toFixed(5)}</td>
            <td>{row.measured_wavelength_nm.toFixed(5)}</td><td>{row.offset_points ?? '—'}</td>
            <td>{row.issue ?? (row.found ? '有效峰' : '未找到有效峰')}
              {row.confirmation_required === true && reviewSample === sample && (isConfirmed(row)
                ? '（已确认）' : <button type="button" disabled={!confirmable}
                  onClick={() => confirmPosition(row)}>确认第 {row.measured_point + 1} 点</button>)}
            </td>
            <td>{source}{reviewSample === sample && capturePoint !== undefined && `（摄谱点 ${capturePoint + 1}）`}</td>
          </tr>})}
        </tbody></table>
      </div>}
      <div className="viewer-dialog-actions"><button className="primary-button" disabled={!p.canSaveMethod || calibrating || reviewSample !== sample || !calibration.positions.length || (mode === 'measured' && !calibration.save_allowed)} onClick={() => void saveCalibration()}>保存位置为方法草稿</button><button className="secondary-button" onClick={() => setDialog(null)}>关闭</button></div>
    </ViewerDialog>}
    {dialog === 'point' && picked != null && <ViewerDialog width={pointDetails ? 560 : 400} title="谱图点位明细" onClose={() => setDialog(null)}>
      {pointDetails ? <SpectrumPointDetails {...pointDetails} point={picked} autoLoad />
        : <p>当前谱带没有分时记录。</p>}
    </ViewerDialog>}
  </LegacyViewingDesk>
}
