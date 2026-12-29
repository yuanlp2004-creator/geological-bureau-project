import { useHardwareStopRetry } from '../../stores/hardwareLockStore'
import { api, type AcquisitionTask } from '../../api'
import { CaptureSpectrumPrint } from './CaptureSpectrumPrint'
import { sampleNumberLabel } from '../../components/sampleNumberLabel'
import type { DeviceCcd } from '../../api/devices'
import { SpectrumInspector, type SpectrumViewRange } from '../../components/SpectrumInspector'
import { stateLabel } from './acquisitionView'
import { captureStatusInput } from './spectroscopyStatus'
import { SpectroscopyConsole } from './SpectroscopyConsole'
import { useEffect, useState, type ReactNode } from 'react'
import { useSampleManagement, type ManageSamples } from '../../components/useSampleManagement'
import { CaptureBandList } from './CaptureBandList'
import { captureRecords, captureSequences, sampleSessionId } from './captureRecords'
import { useCaptureRecordNumbers } from './useCaptureRecordNumbers'
import { useCaptureObservation } from './useCaptureObservation'
import { CaptureTurnPages } from './CaptureTurnPages'
import { useFixedSpectrumView } from '../../components/useFixedSpectrumView'
import { SpectroscopyToolButton } from '../../components/SpectroscopyToolButton'
import { CaptureMeasurement, useCaptureMeasurement } from './CaptureMeasurement'
import { CompletedSampleConcentrations } from '../../components/SampleConcentrationRows'
import { AcquisitionMonitoring } from './AcquisitionMonitoring'
import { briefCompensation } from '../../components/SampleCompensation'
import type { AcquisitionIntervention } from '../../api/acquisition'
import type { SampleQueue } from '../../api/sampleQueues'

// 父页面统一持有草稿、选中项和请求状态。
type PanelProps = {
  token: string
  active?: boolean
  canExport: boolean
  canReadSpectra: boolean
  canReadAnalysis: boolean
  canReadMethods: boolean
  canWrite: boolean
  canWriteSamples: boolean
  sampleMode: boolean
  onToast: (message: string) => void
  finish: () => void
  canFinish: boolean
  inputToolbar?: ReactNode
  sampleInput?: ReactNode
  selected: AcquisitionTask | null
  formalTask?: AcquisitionTask | null
  onManageSamples?: ManageSamples
  recordTasks?: readonly AcquisitionTask[]
  recordQueue?: SampleQueue
  hasQueuedSample?: boolean
  sampleReady?: boolean
  onShowFormalTask: () => void
  onChooseTurnTask: (id: number) => void
  apply: (action: "start" | "preheat" | "pause" | "resume" | "stop", turnIndex?: number, singleTurn?: boolean) => Promise<void>
  intervene: (decision: AcquisitionIntervention) => Promise<void>
  busy: boolean
  canExecute: boolean
  canStart: boolean
  canPreheat: boolean
  ccdIndex: number
  setCcdIndex: React.Dispatch<React.SetStateAction<number>>
  selectedCcd: Pick<DeviceCcd, 'ccd_index'> | undefined
  selectedPoints: number[]
}

export function SampleAcquisitionMonitor({
  token, active = true, canExport, canReadSpectra, canReadAnalysis, canReadMethods, canWrite, onToast, finish, canFinish, inputToolbar, sampleInput,
  selected,
  canWriteSamples, sampleMode,
  formalTask, onManageSamples, recordTasks = [], recordQueue, hasQueuedSample = false, sampleReady = false,
  onShowFormalTask,
  onChooseTurnTask,
  apply, intervene,
  busy,
  canExecute,
  canStart,
  canPreheat,
  ccdIndex,
  setCcdIndex,
  selectedCcd,
  selectedPoints,
}: PanelProps) {
  const fixed = useFixedSpectrumView(!sampleMode)
  const retryStop = useHardwareStopRetry(selected?.task_kind === 'evaporation' ? 'evaporation-acquisition' : 'sample-acquisition',
    selected?.active_capture_id ?? selected?.id)
  const running = Boolean(selected && ['countdown', 'pre_excitation', 'burn', 'dark'].includes(selected.status))
  const captureStatus = captureStatusInput(selected)
  const acquiring = running || captureStatus.status === 'stopping' || captureStatus.status === 'continuing'
  const enabled = Boolean(selected && !busy && canExecute)
  const isPreheat = selected?.sample_kind === 'preheat'
  const retries = selected?.monitoring?.retry_limit ?? 0
  const showRepeats = Boolean(selected && selected.repeat_count > 1 &&
    (running || selected.status === 'paused' || selected.status === 'between_repeats'))
  const formal = isPreheat ? formalTask : selected
  const formalEnded = Boolean(formal && ['completed', 'failed', 'stopped'].includes(formal.status))
  const [sampleId, setSampleId] = useState<number | null>(null)
  const [band, setBand] = useState<{ key: string; points: number[]; sha256: string; canAdjustExposure?: boolean } | null>(null)
  const [error, setError] = useState('')
  const [preheatSpectrum, setPreheatSpectrum] = useState<{ key: string; points: number[]; sha256?: string } | null>(null)
  const [preheatError, setPreheatError] = useState<{ key: string; message: string } | null>(null)
  const [printView, setPrintView] = useState<{ key: string; range: SpectrumViewRange }>()
  const [measurementOpen, setMeasurementOpen] = useState(false)
  const sampleTurns = formal?.turns
  const awaitingTurn = selected?.status === 'paused' && selected.turns?.awaiting_turn
  const simulationTransport = selected?.profile.transport === 'simulator' && canExecute &&
    (running || selected.status === 'paused' && !awaitingTurn && !selected.monitoring?.state.awaiting_intervention)
  const lockedTurn = acquiring || selected?.status === 'paused' && !awaitingTurn
  const nextTurn = hasQueuedSample || formal?.status === 'between_repeats' ? 0 : sampleTurns?.turn_index ?? 0
  const [viewTurn, setViewTurn] = useState(0)
  useEffect(() => { setViewTurn(selected?.capture_turn?.turn_index ?? nextTurn) }, [selected?.id, nextTurn])
  const turnIndex = selected?.capture_turn?.turn_index ?? (lockedTurn ? nextTurn : viewTurn)
  const turn = sampleTurns?.plan.find(item => item.turn_index === turnIndex)
  const angle = turn?.angle_deg ?? selected?.capture_turn?.angle_deg
  const visibleCcds = (isPreheat ? selected?.ccd_indices : turn?.ccd_indices) ?? selected?.ccd_indices ?? []
  const ccd = visibleCcds.includes(ccdIndex) ? ccdIndex : visibleCcds[0] ?? ccdIndex
  const liveCcd = selected?.last_event?.ccds.find(item => item.ccd_index === ccd)
  const livePoints = selected?.turns?.multiple && (!selected.turns.positioned || turnIndex !== selected.turns.turn_index)
    ? [] : liveCcd?.points ?? (selectedCcd?.ccd_index === ccd ? selectedPoints : [])
  const readyAngle = !sampleTurns?.multiple || turnIndex === nextTurn
  const startAngle = sampleTurns?.multiple ? nextTurn : undefined
  const pages = sampleTurns ? sampleTurns.plan.map(item => ({ ...item, state:
    formal?.status === 'completed' || (formal?.status !== 'between_repeats' && item.turn_index < sampleTurns.completed_turns) ? '已采' :
    item.turn_index === nextTurn && lockedTurn && !isPreheat ? '采集中' : item.turn_index === nextTurn && canStart ? '待开始' : '待采' })) :
    (formal?.capture_turns ?? []).map(item => ({ ...item, state: stateLabel[item.status as AcquisitionTask['status']] ?? item.status }))
  const turnPages = <CaptureTurnPages pages={pages} current={turnIndex} disabled={busy || lockedTurn || Boolean(isPreheat && sampleTurns)}
    choose={index => {
      if (sampleTurns) setViewTurn(index)
      else {
        const page = formal?.capture_turns?.find(item => item.turn_index === index)
        if (page) onChooseTurnTask(page.id)
      }
    }} />
  const preheatComplete = selected?.sample_kind === 'preheat' && selected.status === 'completed'
  const preheatKey = `${token}:${selected?.id}:${ccd}:${preheatComplete}`
  // The saved record owns the plot, exposure and print data only. The live task
  // continues to own the right-hand input, turn order and all device operations.
  const { sources, completed } = captureRecords(formal, recordTasks)
  const observedSample = isPreheat || acquiring ? undefined : completed.find(sample => sample.id === sampleId)
  const plotTask = observedSample ? sources.get(observedSample.task_id)! : selected
  const session = sampleMode && formal ? sampleSessionId(formal) : undefined
  const numberTask = observedSample?.task_id ?? formal?.id
  const group = active && sampleMode && formal ? session ? `session:${session}` : `task:${numberTask}` : null
  const numbered = session ? completed : completed.filter(sample => sample.task_id === numberTask)
  const recordNumbers = useCaptureRecordNumbers(token, group, numbered.map(sample => `sample:${sample.id}`).join(','),
    canReadSpectra, canWriteSamples, busy || acquiring || isPreheat || selected?.status === 'paused', onToast)
  const sequences = captureSequences(completed, !session && formal?.queue_id === recordQueue?.id ? recordQueue : undefined)
  const recordName = (sample: typeof completed[number], showOriginal = false) => {
    const record = recordNumbers.names.get(`sample:${sample.id}`)
    const name = record ? record.sample_name : sample.sample_name
    return (showOriginal && sampleMode ? sampleNumberLabel(name, sample) : name) || '未命名'
  }
  const recordSequence = (sample: typeof completed[number]) => {
    const record = recordNumbers.names.get(`sample:${sample.id}`)
    if (record && (session || record.sample_no > 0 || !record.sample_name)) return record.sample_no
    return sequences.get(sample.id)
  }
  const measurementTask = (!observedSample || measurementOpen) && !isPreheat && selected?.task_kind === 'sample' ? selected : undefined
  const measuring = measurementOpen && Boolean(measurementTask)
  const canShowConcentrations = active && sampleMode && !isPreheat && !measuring && canReadAnalysis
  const measurement = useCaptureMeasurement(token, measuring ? measurementTask : undefined, turnIndex, ccd)
  const observedSlot = observedSample?.bands.findIndex(item => item.ccd_index === ccd && (!plotTask?.turns || item.turn_index === turnIndex)) ?? -1
  const observedKey = `${token}:${plotTask?.id}:${observedSample?.id}:${turnIndex}:${ccd}`
  const [turnPreview, setTurnPreview] = useState<{ key: string; points?: number[]; error?: string } | null>(null)
  const previewKey = awaitingTurn && !observedSample && turnIndex < nextTurn ? `${observedKey}:${selected?.current_repeat_index}` : null
  useEffect(() => {
    if (!previewKey || !selected) return
    let live = true
    const query = `?phase=burn&ccd_index=${ccd}&turn_index=${turnIndex}&repeat_index=${selected.current_repeat_index}&include_points=true`
    void api.acquisitionFrames(token, selected.id, query).then(frames => {
      if (live) setTurnPreview({ key: previewKey, points: frames.filter(frame => !frame.damaged).pop()?.points })
    }).catch(error => {
      if (live) setTurnPreview({ key: previewKey, error: error instanceof Error ? error.message : '读取本转角燃烧帧失败' })
    })
    return () => { live = false }
  }, [previewKey])
  useEffect(() => { setSampleId(null) }, [selected?.id])
  useEffect(() => { if (acquiring) setSampleId(null) }, [acquiring])
  // A previously prepared draft has no bands of its own. Keep the last saved
  // record in this session visible while the controls target the draft.
  const showSessionResult = sampleReady && session && formal?.status === 'draft'
  const newestSampleId = completed.filter(sample => showSessionResult || sample.task_id === formal?.id)
    .sort((a, b) => Date.parse(b.completed_at ?? b.created_at) - Date.parse(a.completed_at ?? a.created_at) || b.id - a.id)[0]?.id
  useEffect(() => {
    if (active && !isPreheat && newestSampleId !== undefined &&
      (showSessionResult || ['completed', 'between_repeats', 'stopped', 'failed'].includes(selected?.status ?? ''))) setSampleId(newestSampleId)
  }, [active, selected?.id, selected?.status, newestSampleId, isPreheat, showSessionResult])
  useEffect(() => {
    setBand(null); setError('')
    if (!observedSample) return
    let cancelled = false
    void api.acquisitionBands(token, observedSample.id, true).then(bands => {
      if (cancelled) return
      const next = bands.find(item => item.ccd_index === ccd && (!plotTask?.turns || item.turn_index === turnIndex))
      if (!next?.mean_points?.length) return setError('当前CCD没有已保存谱带')
      setBand({ key: observedKey, points: next.mean_points, sha256: next.mean_sha256, canAdjustExposure: next.can_adjust_exposure })
    }).catch(failure => { if (!cancelled) setError(failure instanceof Error ? failure.message : '读取已保存谱带失败') })
    return () => { cancelled = true }
  }, [token, observedSample?.id, ccd, observedKey])
  // Keep the last burn trace while dark frames finish; warm-up has no formal mean band.
  useEffect(() => {
    if (selected?.sample_kind === 'preheat' && !preheatComplete && selected.burn_frames_captured > 0
      && selected.dark_frames_captured === 0 && liveCcd?.points?.length)
      setPreheatSpectrum({ key: preheatKey, points: liveCcd.points, sha256: liveCcd.points_sha256 })
  }, [selected?.sample_kind, selected?.burn_frames_captured, selected?.dark_frames_captured, preheatComplete,
    liveCcd, preheatKey])
  useEffect(() => {
    if (!preheatComplete || !selected || preheatSpectrum?.key === preheatKey) return
    let cancelled = false
    setPreheatError(null)
    const request = new AbortController()
    // Reconstruct the completed observation with the same interval and dark-frame calculation used for calibration.
    void api.acquisitionObservationBand(token, selected.id, { ccd_index: ccd, repeat_index: selected.current_repeat_index, turn_index: turnIndex },
      1, selected.burn_frame_count, request.signal).then(data => {
      if (cancelled) return
      setPreheatSpectrum({ key: preheatKey, points: data.points })
    }).catch(failure => {
      if (!cancelled) setPreheatError({ key: preheatKey, message: failure instanceof Error ? failure.message : '读取预热谱图失败' })
    })
    return () => { cancelled = true; request.abort() }
  }, [preheatComplete, selected?.id, token, ccd, turnIndex, preheatKey, preheatSpectrum?.key])
  const observed = observedSample ? band?.key === observedKey ? band : null : null
  const preheat = preheatSpectrum?.key === preheatKey ? preheatSpectrum : null
  const preview = turnPreview?.key === previewKey ? turnPreview : null
  const points = measuring ? measurement.frame?.points ?? []
    : observedSample ? observed?.points ?? []
    : preheatComplete ? preheat?.points ?? (selected?.dark_frames_captured === 0 ? livePoints : []) : previewKey ? preview?.points ?? [] : livePoints
  const measurementMatchesPlot = !measuring || !measurement.scope || measurement.scope.ccd === ccd && measurement.scope.turn === turnIndex
  const detailSample = measuring && measurement.scope
    ? completed.find(sample => sample.task_id === measurementTask?.id && sample.repeat_index === measurement.scope?.repeat) : observedSample
  const detailSlot = detailSample?.bands.findIndex(band => band.ccd_index === ccd
    && (!plotTask?.turns || band.turn_index === turnIndex) && band.storage_mode === 'full_interval') ?? -1
  const liveDetails = selected && !detailSample && !selected.monitoring?.state.awaiting_intervention && measurementMatchesPlot
    && (measuring ? measurement.frame?.points.length && measurement.scope
      : preheatComplete || preview?.points?.length || lockedTurn && selected.burn_frames_captured > 0)
  const detailRepeat = (measuring ? measurement.scope?.repeat : selected?.current_repeat_index) ?? 0
  const pointDetails = detailSample && detailSlot >= 0 && canReadSpectra && measurementMatchesPlot
    ? { token, recordId: `sample:${detailSample.id}`, ccd: detailSlot, onToast, canOutput: canExport,
        sampleName: recordName(detailSample) }
    : selected && liveDetails ? {
        token, recordId: `capture:${selected.id}:${turnIndex}:${detailRepeat}:${selected.monitoring?.state.attempt ?? 0}`,
        ccd, onToast, canOutput: false, bandName: selected.name,
        capture: { taskId: selected.id, turn_index: turnIndex, repeat_index: detailRepeat },
        frameRevision: `${selected.burn_frames_captured}:${selected.dark_frames_captured}:${selected.status}`,
      } : undefined
  const stableMeasurement = measuring && measurement.held && measurementMatchesPlot && measurement.scope && measurement.frame?.frame_sha256
  const savedBand = observedSlot >= 0 ? observedSample?.bands[observedSlot] : undefined
  const sampleTitle = (savedBand?.storage_mode ?? turn?.storage_mode ?? formal?.storage_mode) === 'full_interval'
    ? '全时样品' : '均值样品'
  const canExpose = Boolean(!measuring && (preheatComplete || savedBand?.storage_mode === 'full_interval'
    || savedBand?.storage_mode === 'averaged' && observed?.canAdjustExposure))
  const plotTurn = plotTask?.turns?.plan.find(item => item.turn_index === turnIndex)
  const defaultInterval: [number, number] = [isPreheat ? 1 : plotTurn?.start_frame ?? 1,
    (isPreheat ? selected?.burn_frame_count : plotTurn?.end_frame ?? plotTask?.burn_frame_count) ?? 1]
  const captureLines = useCaptureObservation({ token, task: plotTask, canReadMethods, active, turnIndex, ccd, ccdIndices: visibleCcds,
    chooseCcd: setCcdIndex, onToast, defaultInterval, fixedView: fixed.enabled,
    savedRepeat: sampleMode && !measuring ? observedSample?.repeat_index : undefined,
    canWrite: canWrite && !retryStop,
    canInspect: Boolean(active && !busy && points.length && (stableMeasurement || !acquiring && !measuring && (observed || preheatComplete && preheat))),
    readScope: stableMeasurement && measurement.scope && measurement.frame ? {
      key: `frame:${measurement.scope.repeat}:${measurement.scope.frame}:${selected?.monitoring?.state.attempt ?? 0}`,
      source: { repeat_index: measurement.scope.repeat, frame_index: measurement.scope.frame, turn_index: turnIndex, ccd_index: ccd,
        frame_sha256: stableMeasurement }, canExpose: false,
    } : !measuring && selected && (observedSample || preheatComplete) ? {
      key: preheatComplete ? 'preheat' : `sample:${observedSample?.id}`,
      source: { repeat_index: observedSample?.repeat_index ?? selected.current_repeat_index, turn_index: turnIndex, ccd_index: ccd },
      canExpose, manualExposureOnly: savedBand?.storage_mode === 'averaged',
    } : null,
  })
  const plottedPoints = captureLines.appliedBand?.values ?? points
  const observationAxis = captureLines.observationAxis
  const plotDetails = pointDetails && observationAxis ? { ...pointDetails, observationAxis } : pointDetails
  const displayError = preview?.error || (!observedSample && preheatComplete ? preheatError?.key === preheatKey ? preheatError.message : '' : error)
  const recordIndex = completed.findIndex(sample => sample.id === sampleId)
  const canBrowseRecords = !busy && !acquiring && !isPreheat && !recordNumbers.recordLocked
  const management = useSampleManagement(completed.map(item => ({ ...item, name: recordName(item, true) })),
    observedSample?.id ?? null, !active || !canBrowseRecords || measuring || !formalEnded || Boolean(retryStop),
    onManageSamples && (async (change, focusId) => {
      await onManageSamples(change, focusId)
      setSampleId(focusId ?? null)
    }), onToast)
  const measurementAction = measurementTask && <SpectroscopyToolButton icon="crosshair" label="测量观察" aria-pressed={measuring}
    onClick={() => { measurement.reset(); setMeasurementOpen(value => !value) }} />
  const interval = captureLines.appliedBand?.interval
  const printKey = `${observedKey}:${interval?.join('-') ?? 'stored'}`
  useEffect(() => { setPrintView(undefined) }, [printKey, active, acquiring, measuring])
  const range = printView?.key === printKey ? printView.range : undefined
  const monitoring = selected?.task_kind === 'sample' && !isPreheat ? selected.monitoring : undefined
  const reviewing = observedSample && !measuring && !monitoring?.state.awaiting_intervention &&
    !retryStop && (selected?.status === 'completed' || selected?.status === 'between_repeats')
  const notice = observedSample?.compensation_notice
  const summary = monitoring?.state.last_summary
  const showSaved = reviewing && (observedSample.task_id !== selected.id || observedSample.id !== newestSampleId ||
    !summary || summary === notice || monitoring?.state.status !== 'alert')
  return (
    <SpectroscopyConsole className="acquisition-monitor" commandShortcuts={active} showSimulationTransport={simulationTransport}
      inputToolbar={inputToolbar} sampleInput={sampleInput} sampleReady={sampleReady}
      monitoring={showSaved ? notice && <div className="capture-monitoring" data-monitoring-state="alert"
        role="status" title={notice}>{briefCompensation(notice)}</div> : selected && monitoring &&
        <AcquisitionMonitoring key={selected.id} monitoring={monitoring} acquiring={acquiring} enabled={enabled} intervene={intervene} />}
      topActions={<><SpectroscopyToolButton icon="sample-input" label="录入已摄样品编号"
        disabled={!sampleMode || !recordNumbers.canEdit} onClick={recordNumbers.edit} />
        {captureLines.actions}
        {measurementAction}</>}
      turnPages={turnPages}
      bandTitle={formal?.task_kind === 'evaporation' ? '蒸发数据' : sampleTitle}
      showRepeats={selected?.task_kind !== 'evaporation'}
      context={isPreheat ? <>
        <span>预热观察（不生成正式谱带）</span>
        <button type="button" disabled={busy || !canFinish || !formal} onClick={onShowFormalTask}>返回正式任务</button>
      </> : (angle !== undefined || showRepeats || retries > 0) && <>
        {angle !== undefined && <span>{angle}°{turn?.key_band ? ' · 关键波段' : ''}
          {awaitingTurn ? ` · 等待 ${sampleTurns?.plan[nextTurn]?.angle_deg}° 摄谱` : sampleTurns?.multiple && canStart && readyAngle ? ' · 试样摄谱将连续采集' : ''}</span>}
        {showRepeats && selected && <span>已完成 {selected.completed_repeats}/{selected.repeat_count} 重复</span>}
        {retries > 0 && <span title="仅在采集故障允许重试时自动再次激发。基线和峰位异常不会触发重采。">故障自动重采上限 {retries} 次</span>}
      </>}
      lineBar={captureLines.lineBar}
      recordTitle={selected?.task_kind === 'evaporation' ? '蒸发谱带名' : '样品编号'}
      recordValue={String(selected?.id ?? '')} recordChoices={selected ? [{ value: String(selected.id), name: selected.sample_name || selected.name }] : []}
      repeats={selected?.repeat_count}
      viewLabel={`${measuring ? '原始燃烧帧' : observedSample ? `已保存谱带 · ${recordName(observedSample, true)} / ${observedSample.repeat_index + 1}` : preheatComplete ? '预热燃烧谱图 · 仅观察' : '实时谱图'}${turn ? ` · ${turn.angle_deg}°` : ''}`}
      records={<><CaptureBandList management={management} title={!sampleMode ? '蒸发谱带' : sampleTitle}
        actions={sampleMode && recordNumbers.actions} variant={sampleMode ? 'sample' : 'band'} showReturn={sampleMode}
        emptyText={isPreheat ? '尚无正式谱带。预热仅供观察，不生成正式谱带。' : '当前任务没有已保存的正式谱带。'}
        rows={completed.map(sample => {
          const name = recordName(sample, true)
          const sequence = sampleMode ? recordSequence(sample) : undefined
          return { id: sample.id, name, notice: sample.compensation_notice,
            detail: sampleMode ? [sequence && sequence > 0 ? `样品序号 ${sequence}` : null, `重复 ${sample.repeat_index + 1}`,
              selected?.turns?.multiple ? `${selected.turns.plan.length} 转角` : null,
              `${new Set(sample.bands.map(band => band.ccd_index)).size} CCD`].filter(Boolean).join(' · ') : undefined,
            concentrations: canShowConcentrations && <CompletedSampleConcentrations key={`${sample.id}:${captureLines.positionRevision}`}
              centers={observedSample?.id === sample.id ? captureLines.previewCenters : undefined}
              token={token} sample={sample} name={name} inherited={observedSample?.id === sample.id && captureLines.inherited} /> }
        })}
        selected={measuring ? null : observedSample?.id ?? null} disabled={!canBrowseRecords} onChoose={id => {
          setMeasurementOpen(false)
          measurement.reset()
          setSampleId(id)
        }} />{recordNumbers.dialog}</>}
      finish={{ run: finish, enabled: canFinish }} name={formal?.name ?? selected?.name} {...captureStatus}
      start={{ run: () => apply('start', startAngle), enabled: enabled && canStart && (hasQueuedSample || readyAngle),
        disabledReason: formalEnded && !canStart && !hasQueuedSample ? (formal?.status === 'completed' ? '正式任务已结束，请选择待测样品或新建任务' : '正式任务已结束，可按原条件重测')
          : !readyAngle && !hasQueuedSample ? '请先从当前待采转角开始' : undefined }}
      singleTurn={sampleTurns?.multiple || formal?.capture_turn?.multiple ? { run: () => apply('start', startAngle, true), enabled: enabled && canStart && readyAngle,
        disabledReason: !readyAngle ? '请先从当前待采转角开始' : undefined } : undefined}
      preheat={{ run: () => apply('preheat', sampleTurns ? turnIndex : undefined), enabled: enabled && canPreheat }}
      pause={{ run: () => apply('pause'), enabled: enabled && running && simulationTransport }}
      resume={{ run: () => apply('resume'), enabled: enabled && simulationTransport && selected?.status === 'paused' }}
      stop={{ run: () => apply('stop'), unconfirmed: retryStop, required: retryStop || selected?.active_capture_id !== undefined,
        enabled: enabled && (retryStop || selected?.active_capture_id !== undefined
        || ['countdown', 'pre_excitation', 'burn', 'dark', 'paused', 'stopping', 'between_repeats'].includes(selected?.status ?? ''))
        && (retryStop || !selected?.monitoring?.state.awaiting_intervention) }}
      timingTask={selected}
      progress={selected ? [
        { label: isPreheat ? '预热进度' : '总进度', value: `${selected.progress.toFixed(1)}%`, current: selected.progress, maximum: 100 },
        { label: '当前阶段', value: selected.last_message || stateLabel[selected.status], title: selected.last_message || stateLabel[selected.status] },
        { label: '燃烧帧 / 暗帧', value: `${selected.burn_frames_captured}/${selected.burn_frame_count} · ${selected.dark_frames_captured}/${selected.dark_frame_count}` }
      ] : []}
      ccd={ccd} ccdIndices={selected?.ccd_indices ?? []} onCcdChange={setCcdIndex}
      hash={measuring ? measurement.frame?.frame_sha256 ?? undefined : observedSample ? observed?.sha256 : preheatComplete ? preheat?.sha256 : selected?.last_event?.details?.sha256}>
      {detailDock => selected && <>
        {displayError && <p role="alert">{displayError}</p>}
        {measuring && <CaptureMeasurement observation={measurement} />}
        <SpectrumInspector fitPlot iconToolbar classic captureView grayscale={Boolean(observed && !measuring)}
          emptyHeading={sampleMode ? '暂无样品谱带' : '暂无蒸发谱带'}
          key={`${selected.id}:${turnIndex}:${ccd}:${observedSample?.id ?? 'live'}`} points={plottedPoints}
          wavelengths={measurementMatchesPlot ? captureLines.wavelengths : undefined}
          ccdIndex={measuring ? measurement.scope?.ccd ?? ccd : ccd}
          markers={measurementMatchesPlot ? captureLines.markers : []} focusPoint={measurementMatchesPlot ? captureLines.focusPoint : null} focusRevision={captureLines.focusRevision}
          context={{ fixed, scope: `${selected.task_kind}:${selected.method_id}:${selected.method_version}:${turnIndex}:${ccd}`, pointDetails: plotDetails, detailDock,
            record: `${plotTask?.id}:${turnIndex}:${observedSample?.id ?? 'live'}`, followingLine: captureLines.followingLine,
            lineMenu: captureLines.lineMenu, chooseMarker: captureLines.chooseMarker }}
          ccdNavigation={{ current: ccd, indices: visibleCcds, choose: setCcdIndex }}
          label={measuring ? `CCD ${(measurement.scope?.ccd ?? ccd) + 1} 原始燃烧帧` : `CCD ${ccd + 1} ${previewKey ? '燃烧帧（本轮尚未完成）' : !observedSample && preheatComplete ? '预热燃烧谱图（仅观察）' : `${selected.task_kind === 'evaporation' ? '蒸发' : '样品'}${observedSample ? '已保存均值谱带' : '采集曲线'}`}${angle === undefined ? '' : ` · ${angle}°`}`}
          physicalScale={{ pointWidthUm: selected.layout.point_width_um, screenWidthMm: selected.profile.screen_width_mm, screenResolutionPx: selected.profile.screen_resolution_px }}
          bandNavigation={{ previous: () => setSampleId(completed[recordIndex - 1]?.id ?? null), next: () => setSampleId(completed[recordIndex + 1]?.id ?? null),
            canPrevious: !measuring && canBrowseRecords && recordIndex > 0,
            canNext: !measuring && canBrowseRecords && recordIndex < completed.length - 1 }}
          onPrint={canExport && !measuring ? range => setPrintView({ key: printKey, range }) : undefined}
          printDisabledReason={measuring ? '切回已保存谱带后可打印' : busy || acquiring ? '采集操作完成后可打印' : !observedSample ? '选择左侧已保存谱带后可打印' : !observed || captureLines.reading ? '等待谱带读取完成' : undefined}
          emptyText={measurement.error || displayError || (measuring ? '等待已入库的原始燃烧帧…' : observedSample ? '正在读取已保存谱带…' : preheatComplete || previewKey ? '正在读取燃烧帧…' : '开始采集后显示实时 CCD 曲线')} />
        {range && observedSample && observed && !measuring && !acquiring && canExport &&
          <CaptureSpectrumPrint token={token} name={`摄谱-${recordName(observedSample)}-CCD${ccd + 1}`}
            onClose={() => setPrintView(undefined)} onToast={onToast} render={async options => {
              const recordId = `sample:${observedSample.id}`
              return (await api.printSpectrumPdf(token, recordId, {
                ...options, visible_x_axis: 'point_index', intensity_mode: 'legacy_2_0_2',
                visible_x_min: range.xMin - 1, visible_x_max: range.xMax - 1, visible_y_min: range.yMin, visible_y_max: range.yMax,
                ccd: observedSlot, line: 0, mode: 'mean', reference_shift: 0,
                reference_offset_points: observationAxis?.offsetPoints,
                selected_record_ids: [recordId], priority_record_id: recordId, frame_phase: 'burn', frame_index: 0,
                exposure_start: interval?.[0], exposure_end: interval?.[1],
                capture_turn_index: interval && savedBand?.storage_mode === 'averaged' ? turnIndex : undefined,
              })).blob
            }} />}
      </>}
    </SpectroscopyConsole>
  )
}
