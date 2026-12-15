import { activeCaptureTask, captureActivity, checkCaptureShutdown, ensureCaptureConnection, useCaptureFormFeedback, useRunningCapture } from './captureConnection'
import { groupedCaptureTasks, updateCaptureTask } from './CaptureTurnPages'
import { RefreshCw } from 'lucide-react'
import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { api, type AcquisitionOptions, type AcquisitionTask } from '../../api'
import { ApiError } from '../../api/client'
import type { AcquisitionIntervention, AcquisitionMonitoringOptions } from '../../api/acquisition'
import type { SampleQueue, SampleQueueItem } from '../../api/sampleQueues'
import { reportInvalidNumericInput } from '../../components/NumericInput'
import { useConfirmation } from '../../components/ActionConfirmation'
import { PageFileActions } from '../../components/PageFileActions'
import { EMPTY_POINTS, Props, stateLabel } from './acquisitionView'
import { acquisitionHistory, loadAcquisitionList, taskPageSize, type HistoryPage } from './acquisitionHistory'
import { sampleRecordTasks, sampleSessionId } from './captureRecords'
import { SampleAcquisitionForm } from './SampleAcquisitionForm'
import { EvaporationAcquisitionForm } from './EvaporationAcquisitionForm'
import { bandSeries, completedBand, prepareBandTurn, PreliminaryBandInput, sameCaptureSetup, useCompletedBandTurns, useContinuousBandOverride, useNextBandName } from './PreliminaryBand'
import { SampleAcquisitionMonitor } from './SampleAcquisitionMonitor'
import { useSpectroscopySession, type SpectroscopyMode } from './spectroscopySession'
import { SpectroscopyTaskDialog } from './SpectroscopyTaskDialog'
import { captureTaskPresentation, SpectroscopyTaskList } from './SpectroscopyTaskList'
import { SampleInputToolButton } from './SampleInputToolButton'
import { SampleQueuePage } from '../sampleQueues/SampleQueuePage'
import { acquireHardwareOperation, hardwareLockStore, useHardwareOwner, useHardwareStopRetry } from '../../stores/hardwareLockStore'

function nextQueuedSample(queue: SampleQueue | undefined, task: AcquisitionTask | null | undefined) {
  if (!queue || !task || queue.id !== task.queue_id) return
  const current = queue.items.findIndex(item => item.id === task.queue_item_id)
  if (current < 0) return
  return queue.items.find((item, index) => index > current && !item.spectrum_hash && item.repeats > 0)
}

function nextTaskName(method: string, tasks: AcquisitionTask[]) {
  const now = new Date()
  const pad = (value: number) => String(value).padStart(2, '0')
  const stamp = `_${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}_${pad(now.getHours())}${pad(now.getMinutes())}`
  const prefix = method.replace(/[\\/:*?<>|" ]/g, '_')
  const used = new Set(tasks.map(item => item.name.toLowerCase()))
  for (let index = 1; ; index++) {
    const suffix = index === 1 ? stamp : `${stamp}_${index}`
    const name = prefix.slice(0, 120 - suffix.length) + suffix
    if (!used.has(name.toLowerCase())) return name
  }
}

export function AcquisitionWorkspace({ token, canWrite, canExecute, onToast, taskKind, actionsTarget, onCaptureChange, canExport = false, canReadSpectra = false, canReadMethods = false, canWriteSamples = false, onOpenSamples, onViewSpectra, currentMethodKey, sampleRequest, active = true }: Props & {
  sampleRequest?: number
  taskKind: AcquisitionTask['task_kind']
  actionsTarget?: HTMLElement | null
  onCaptureChange?: (mode: SpectroscopyMode, capture: boolean) => void
  canExport?: boolean
  canReadSpectra?: boolean
  canReadMethods?: boolean
  canWriteSamples?: boolean
  onOpenSamples?: () => void
  onViewSpectra?: (group: string) => void
  currentMethodKey?: string
  active?: boolean
}) {
  const isSample = taskKind === 'sample'
  const confirm = useConfirmation()
  const owner = isSample ? 'sample-acquisition' : 'evaporation-acquisition'
  const recovery = useMemo(() => ({ owner, read: async () =>
    captureActivity(activeCaptureTask(await api.acquisitionTasks(token, taskKind, false))) }), [owner, token, taskKind])
  useHardwareOwner(token, owner, active, recovery)
  const title = isSample ? '样品摄谱' : '蒸发摄谱'
  const [options, setOptions] = useState<AcquisitionOptions | null>(null)

  const [tasks, setTasks] = useState<AcquisitionTask[]>([])
  const [historyPage, setHistoryPage] = useState<HistoryPage>({ offset: 0, search: '', more: false })
  const handledRequest = useRef<number | undefined>(undefined)

  const [selected, setSelected] = useState<AcquisitionTask | null>(null)
  const [screen, setScreen] = useState<'tasks' | 'capture'>('tasks')
  const [createOpen, setCreateOpen] = useState(false)
  const [sampleEditorOpen, setSampleEditorOpen] = useState(false)
  const [sampleEditorBusy, setSampleEditorBusy] = useState(false)
  const [sampleEditorActions, setSampleEditorActions] = useState<HTMLSpanElement | null>(null)
  // An invalidated queue choice must never silently turn into an unnamed shot.
  const [sampleChoice, setSampleChoice] = useState<'selected' | 'empty' | 'cleared'>('selected')
  const inputCleared = sampleChoice !== 'selected'
  const [captureQueueId, setCaptureQueueId] = useState<number | null>(null)
  const [preparedRow, setPreparedRow] = useState<{ sourceId: number; row: SampleQueueItem } | null>(null)
  const [insertTarget,setInsertTarget]=useState<{queueId:number;itemId:number}|undefined>()
  useEffect(() => { if (screen === 'tasks') { setSampleChoice('selected'); setCaptureQueueId(null); setPreparedRow(null) } }, [screen])
  const createFormId = useId()
  useLayoutEffect(() => {
    onCaptureChange?.(isSample ? 'sample-acquisition' : 'evaporation-acquisition', screen === 'capture')
  }, [isSample, screen, onCaptureChange])

  const createFeedback = useCaptureFormFeedback()

  const [loading, setLoading] = useState(false)

  const [auto, setAuto] = useState(false)
  const autoTask = useRef<number | null>(null)

  useEffect(() => {
    if (!canExecute) setAuto(false)
  }, [canExecute])
  const [busy, setBusy] = useState(false)
  const pageRef = useRef<HTMLDivElement>(null)
  const runningTask = useRunningCapture(owner, tasks)
  const embedded = useSpectroscopySession(owner,
    runningTask ? `${title}任务“${runningTask.name}”尚未结束，请完成或停止后切换摄谱方式。`
      : busy || loading || sampleEditorBusy ? `${title}操作尚未完成，请稍后切换摄谱方式。` : null)
  useEffect(() => {
    if (!runningTask) return
    setSelected(current => current?.id === runningTask.id ? current : runningTask)
    setScreen('capture')
    setCreateOpen(false)
  }, [runningTask, selected?.id])

  const busyRef = useRef(false)

  const pendingStep = useRef<Promise<void> | null>(null)
  const controlPending = useRef(false)
  const selectionGeneration = useRef(0)

  useLayoutEffect(() => {
    selectionGeneration.current++
    if (autoTask.current !== selected?.id) setAuto(false)
    return () => {
      selectionGeneration.current++
    }
  }, [selected?.id, token])

  const [taskName, setTaskName] = useState('')
  const [temporarySample, setTemporarySample] = useState(false)
  const [bandDrafts, setBandDrafts] = useState<Record<number, string>>({})
  const bandNameFor = (task: AcquisitionTask) => bandDrafts[task.id] ??
    (typeof task.excitation_condition.band_name === 'string' ? task.excitation_condition.band_name : '')
  // An immediate return from the list to the very same checked draft must not trigger another exposure.
  const checkedDraft = useRef<{ id: number; profile: number; at: number } | null>(null)
  const rememberDraftCheck = (task: AcquisitionTask) => {
    checkedDraft.current = task.status === 'draft' && task.profile.transport === 'serial' && !task.position_controlled
      ? { id: task.id, profile: task.device_profile_id, at: Date.now() } : null
  }
  useEffect(() => { checkedDraft.current = null }, [active, token, taskKind])
  const [burnCount, setBurnCount] = useState(20)

  const [darkCount, setDarkCount] = useState(8)


  const [preExcitation, setPreExcitation] = useState(1)

  const [samplingPeriod, setSamplingPeriod] = useState(1)




  const [ccdIndex, setCcdIndex] = useState(0)
  const defaultsLoaded = useRef(false)
  const [saveExcitation, setSaveExcitation] = useState(false)
  const advancingTask = useRef<number | null>(null)

  // Only a live, full completion advances the input. Keep the result on screen
  // and do not create a draft, test the port or start a new exposure here.
  useEffect(() => {
    if (!isSample || !active || screen !== 'capture' || !selected?.queue_id || !selected.queue_item_id
      || selected.sample_kind === 'preheat') {
      advancingTask.current = null
      return
    }
    if (['countdown', 'pre_excitation', 'burn', 'dark', 'between_repeats', 'paused'].includes(selected.status)) {
      advancingTask.current = selected.id
      return
    }
    if (selected.status !== 'completed' || advancingTask.current !== selected.id || selected.active_capture_id != null
      || selected.completed_repeats !== selected.repeat_count || inputCleared || sampleEditorOpen) return
    let live = true
    const generation = selectionGeneration.current
    void api.acquisitionOptions(token).then((fresh) => {
      if (!live || generation !== selectionGeneration.current) return
      advancingTask.current = null
      setOptions(fresh)
      const queue = fresh.queues.find(item => item.id === selected.queue_id)
      if (!canWrite || !canExecute || !queue || !queue.items.some(item =>
        item.id === selected.queue_item_id && item.spectrum_hash === selected.result_sha256 && item.spectrum_hash)) return
      const row = nextQueuedSample(queue, selected)
      if (row) setPreparedRow({ sourceId: selected.id, row })
      else onToast('已到样品编号表尾部')
    }).catch((error) => { if (live) onToast(error instanceof Error ? error.message : '刷新待测样品失败') })
    return () => { live = false }
  }, [selected?.id, selected?.status, selected?.queue_id, selected?.queue_item_id, selected?.active_capture_id,
    selected?.completed_repeats, selected?.repeat_count, selected?.result_sha256, isSample, active, screen, canWrite,
    canExecute, inputCleared, sampleEditorOpen, token, onToast])

  const listRequest = useRef<AbortController | null>(null)
  useEffect(() => () => listRequest.current?.abort(), [token, taskKind])
  const load = useCallback(async (offset = 0, search = '') => {
    checkedDraft.current = null
    listRequest.current?.abort()
    const controller = new AbortController()
    listRequest.current = controller
    const { signal } = controller
    const observation = hardwareLockStore.observation(token)
    setLoading(true)
    try {
      const [nextOptions, history] = await loadAcquisitionList(token, taskKind, offset, search, signal)

      if (signal.aborted) return
      if (!defaultsLoaded.current && !isSample && nextOptions.preliminary_defaults) {
        defaultsLoaded.current = true
        const saved = nextOptions.preliminary_defaults.evaporation
        setPreExcitation(saved.pre_excitation_seconds); setSamplingPeriod(saved.sampling_period_seconds)
        setBurnCount(saved.frame_count); setDarkCount(saved.dark_frame_count)
      }
      const matchingTasks = history.tasks.filter((item) => item.task_kind === taskKind)
      const held = hardwareLockStore.getSnapshot()
      if (held.activeOwner === owner && held.activeTaskId != null && !matchingTasks.some(item => item.id === held.activeTaskId)) {
        const task = await api.acquisitionTask(token, held.activeTaskId)
        if (signal.aborted) return
        if (task.task_kind === taskKind) matchingTasks.unshift(task)
      }
      hardwareLockStore.observeCapture(observation, owner, captureActivity(activeCaptureTask(matchingTasks)))
      setOptions(nextOptions)
      setHistoryPage(history.page)
      setTasks(matchingTasks)
      setSelected((current) =>
        matchingTasks.find((item) => item.id === current?.id) ?? matchingTasks[0] ?? null
      )
    } catch (error) {
      if (!signal.aborted)
        onToast(error instanceof Error ? error.message : `无法读取${title}配置`)
    } finally {
      if (!signal.aborted) setLoading(false)
      controller.abort()
      if (listRequest.current === controller) listRequest.current = null
    }
  }, [isSample, onToast, owner, taskKind, title, token])

  useEffect(() => {
    void load()
  }, [load])
  // A capture may append tasks or restore older members of the same batch.
  // Re-read the list when leaving it, keeping the user's search and page.
  const lastScreen = useRef(screen)
  useEffect(() => {
    if (lastScreen.current === 'capture' && screen === 'tasks' && isSample)
      void load(historyPage.offset, historyPage.search)
    lastScreen.current = screen
  }, [screen, isSample, historyPage, load])
  const selectedNeedsPoints = selected?.last_event?.ccds.some((item) => !Array.isArray(item.points)) ?? false

  useEffect(() => {
    if (screen !== 'capture' || !selected || !selectedNeedsPoints) return
    let cancelled = false

    const taskId = selected.id

    const generation = selectionGeneration.current
    const observation = hardwareLockStore.observation(token)
    void api
      .acquisitionTask(token, taskId, true)
      .then((next) => {
        if (cancelled || generation !== selectionGeneration.current) return
        hardwareLockStore.observeCapture(observation, owner, captureActivity(next), taskId)
        setSelected((current) => (current?.id === taskId ? next : current))
      setTasks(current => updateCaptureTask(current, next))
      })
      .catch((error) => {
        if (!cancelled && generation === selectionGeneration.current)
          onToast(error instanceof Error ? error.message : '无法读取采集曲线')
      })
    return () => {
      cancelled = true
    }
  }, [onToast, owner, screen, selected, selectedNeedsPoints, token])

  const deleteTask = async (id: number) => {
    const task = tasks.find(item => item.id === id)
    if (!task || !canWrite || busyRef.current || busy || loading || runningTask) throw new Error('当前摄谱任务无法删除')
    busyRef.current = true
    setBusy(true)
    try {
      await api.deleteAcquisitionTask(token, id)
      const removed = new Set([id, ...(task.capture_turns?.map(turn => turn.id) ?? [])])
      setTasks(current => current.filter(task => !removed.has(task.id)))
      setSelected(current => current && removed.has(current.id) ? null : current)
      onToast(`${title}任务已删除`)
      await load(tasks.length === 1 && historyPage.offset ? historyPage.offset - taskPageSize : historyPage.offset, historyPage.search)
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }

  const knownTasks = useRef(tasks)
  useLayoutEffect(() => { knownTasks.current = tasks }, [tasks])
  const reloadAfterFailure = useCallback(async (id: number, generation: number, preheat = false) => {
    checkedDraft.current = null
    try {
      const fresh = await api.acquisitionTasks(token, taskKind, false)
      const running = activeCaptureTask(fresh)
      const next = running ?? (preheat ? fresh.find(item => item.sample_kind === 'preheat'
        && item.excitation_condition.preheat_source_task_id === id && !knownTasks.current.some(known => known.id === item.id)) : undefined)
        ?? fresh.find(item => item.id === id) ?? await api.acquisitionTask(token, id, true)
      if (generation !== selectionGeneration.current) return
      setTasks(current => updateCaptureTask([...fresh, ...current.filter(t => !fresh.some(item => item.id === t.id))], next))
      if (next.id === id && next.queue_id == null && next.naming_mode === 'post') setSampleChoice('selected')
      setSelected(next)
    } catch (failure) {
      if (generation === selectionGeneration.current)
        onToast(failure instanceof Error ? failure.message : '无法重新读取摄谱状态，请刷新后再试')
    }
  }, [token, taskKind, onToast])

  useEffect(() => {
    const remote = selected?.active_capture_id !== undefined || selected?.profile.transport === 'serial'
    const activeStatus = Boolean(selected && ['countdown', 'pre_excitation', 'burn', 'dark'].includes(selected.status))
    if (
      !active || !canExecute ||
      !selected ||
      !(selected.active_capture_id !== undefined || activeStatus && (auto || remote))
    )
      return
    const generation = selectionGeneration.current

    let cancelled = false

    const timer = window.setInterval(
      () => {
        if (
          cancelled ||
          !remote && autoTask.current !== selected.id ||
          !remote && hardwareLockStore.getSnapshot().status !== 'capturing' ||
          generation !== selectionGeneration.current ||
          busyRef.current ||
          controlPending.current
        )
          return
        busyRef.current = true
        const observation = hardwareLockStore.observation(token)
        const request = (remote ? api.acquisitionTask(token, selected.id, true).then(fresh =>
          fresh.active_capture_id !== undefined && fresh.active_capture_id !== fresh.id
            ? api.acquisitionTask(token, fresh.active_capture_id, true) : fresh) : api.stepAcquisitionTask(token, selected.id))
          .then((next) => {
            if (cancelled || generation !== selectionGeneration.current) return
            hardwareLockStore.observeCapture(observation, owner, captureActivity(next), selected.active_capture_id ?? selected.id)
            setSelected(next)
            setTasks(current => updateCaptureTask(current, next))
            if (['between_repeats', 'completed', 'failed', 'stopped', 'paused'].includes(next.status)) {
              autoTask.current = null
              setAuto(false)
            }
          })
          .catch((error) => {
            if (cancelled || generation !== selectionGeneration.current) return
            setAuto(false)
            autoTask.current = null
            hardwareLockStore.observeFailure(token, observation, error, recovery)
            onToast(error instanceof Error ? error.message : '摄谱推进失败')
            return reloadAfterFailure(selected.id, generation)
          })
          .finally(() => {
            busyRef.current = false
            if (pendingStep.current === request) pendingStep.current = null
          })

        pendingStep.current = request
      },
      remote ? 250 : Math.max(250, 1000 * (selected.status === 'pre_excitation' && selected.pre_excitation_seconds > 0
        ? selected.pre_excitation_seconds : selected.sampling_period_seconds))
    )

    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  // Each successful step refreshes the frame data. Keep the clock running
  // across those renders so request and drawing time don't add to every period.
  }, [active, auto, canExecute, onToast, owner, recovery, reloadAfterFailure, selected?.id, selected?.active_capture_id,
    selected?.profile.transport, selected?.status, selected?.pre_excitation_seconds, selected?.sampling_period_seconds, token])

  const selectedCcd =
    selected?.last_event?.ccds.find((item) => item.ccd_index === ccdIndex) ?? selected?.last_event?.ccds[0]

  const selectedPoints = selectedCcd?.points ?? EMPTY_POINTS

  const boundMethod = options?.methods.find(
    (item) => item.method_id === selected?.method_id && item.method_version === selected?.method_version
  )

  const progressLabel = selected
    ? `${selected.progress.toFixed(1)}% · ${selected.completed_repeats}/${selected.repeat_count} 重复`
    : '--'

  const formalTask = selected?.sample_kind === 'preheat'
    ? tasks.find((task) => task.id === selected.excitation_condition.preheat_source_task_id)
    : selected
  const retryStop = useHardwareStopRetry(owner, selected?.active_capture_id ?? selected?.id)
  const evaporationSeries = !isSample && bandSeries(formalTask)
  const evaporationRecords = evaporationSeries ? tasks.filter(item => item.task_kind === 'evaporation'
    && item.sample_kind !== 'preheat' && item.status === 'completed' && !item.discarded_at
    && bandSeries(item) === evaporationSeries && item.capture_turn?.turn_index === formalTask?.capture_turn?.turn_index) : []
  useCompletedBandTurns(token, !isSample && screen === 'capture' ? formalTask : null, api.acquisitionTask, setTasks, onToast)
  const nextEvaporationName = useNextBandName(formalTask)
  const continuousBandOverride = useContinuousBandOverride()
  const canContinueEvaporation = !isSample && canWrite && canExecute && !runningTask && !retryStop
    && !loading && completedBand(formalTask)
  const canRetest = canWrite && selected?.sample_kind !== 'preheat' && formalTask && (
    ['failed', 'stopped'].includes(formalTask.status) || formalTask.capture_turns?.some(turn => ['failed', 'stopped'].includes(turn.status)))
  const retest = async () => {
    if (!formalTask || !canRetest || busy || loading || runningTask || retryStop || busyRef.current) return
    const operation = acquireHardwareOperation({ owner, kind: 'capture_create' }, onToast)
    if (!operation) return
    const generation = ++selectionGeneration.current
    busyRef.current = true
    setBusy(true)
    checkedDraft.current = null
    try {
      const next = await api.retestAcquisitionTask(token, formalTask.id)
      if (!hardwareLockStore.completeOperation(operation) || generation !== selectionGeneration.current) return
      setTasks(current => [next, ...current])
      setSelected(next)
      setPreparedRow(null)
      setSampleChoice('selected')
      setCaptureQueueId(null)
      onToast('已创建独立重测任务，请核对后点击试样摄谱')
    } catch (error) {
      hardwareLockStore.failOperation(operation, error, recovery)
      if (generation === selectionGeneration.current) onToast(error instanceof Error ? error.message : '创建重测任务失败')
      await reloadAfterFailure(formalTask.id, generation)
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }
  const chooseEvaporationTurn = async (id: number) => {
    if (busy || loading || runningTask || busyRef.current || controlPending.current) return
    const operation = acquireHardwareOperation({ owner, kind: 'capture_choose', taskId: id }, onToast)
    if (!operation) return
    const generation = ++selectionGeneration.current
    setBusy(true)
    try {
      const next = await api.acquisitionTask(token, id, true)
      if (!hardwareLockStore.completeOperation(operation, { capture: captureActivity(next) ?? undefined })) return
      if (generation !== selectionGeneration.current) return
      setSelected(next)
      setTasks(current => updateCaptureTask(current, next))
    } catch (error) {
      hardwareLockStore.failOperation(operation, error, recovery)
      if (generation === selectionGeneration.current) onToast(error instanceof Error ? error.message : '读取转角摄谱失败')
    } finally { setBusy(false) }
  }
  const inputTask = formalTask ?? selected
  const inputQueue = options?.queues.find(item => item.id === (captureQueueId ?? inputTask?.queue_id))
  const sessionId = inputTask && sampleSessionId(inputTask)
  const availableTasks = tasks.filter(item => item.sample_kind !== 'preheat' && (!isSample || (
    item.method_id === inputTask?.method_id && item.method_version === inputTask?.method_version
    && (!sessionId || sampleSessionId(item) === sessionId)
    && (inputQueue ? item.queue_id === inputQueue.id : !item.queue_id))))
  const pendingSamples = sampleChoice === 'cleared' ? [] : inputQueue?.items.filter(item =>
    !item.spectrum_hash && item.repeats > 0 && !availableTasks.some(task => task.queue_item_id === item.id)) ?? []
  const nextItem = sampleChoice === 'cleared' ? undefined : nextQueuedSample(inputQueue, inputTask)
  const existingNext = nextItem && availableTasks.find(task => task.queue_item_id === nextItem.id)
  const preview = preparedRow && preparedRow.sourceId === inputTask?.id ? preparedRow.row : undefined
  const previewDraft = preview && availableTasks.find(task => task.queue_item_id === preview.id
    && (sessionId ? sampleSessionId(task) === sessionId : task.name === inputTask?.name))
  const pending = !inputCleared && canWrite && canExecute && preview && (
    previewDraft ? previewDraft.status === 'draft'
      && previewDraft.device_profile_id === inputTask?.device_profile_id
    : pendingSamples.some(row => row.id === preview.id && row.queue_id === preview.queue_id
      && row.pre_name === preview.pre_name && row.post_name === preview.post_name && row.repeats === preview.repeats))
    ? preview : undefined
  const inputValue = pending ? (previewDraft ? `task:${previewDraft.id}` : `queue:${pending.id}`)
    : !inputCleared && inputTask ? `task:${inputTask.id}` : ''
  const alreadyRetried = Boolean(isSample && sessionId && formalTask && availableTasks.some(item =>
    item.id > formalTask.id && item.queue_item_id === formalTask.queue_item_id))
  const canRepeatStopped = canRetest && !retryStop && !runningTask && !inputCleared && !preview && canExecute && !alreadyRetried
  const sampleRecords = isSample ? sampleRecordTasks(tasks, formalTask) : []
  const latestSampleId = sampleRecords.reduce((id, item) => Math.max(id, item.id), formalTask?.id ?? 0)
  const clearedAfterTaskId = sampleChoice === 'cleared' && formalTask?.queue_id != null
    && ['draft', 'between_repeats', 'completed', 'stopped', 'failed'].includes(formalTask.status) ? latestSampleId : undefined
  const nextUnnamed = isSample && sessionId && !preview && !runningTask && !retryStop && canWrite && canExecute
    && formalTask && !formalTask.samples.some(sample => sample.discarded)
    && (clearedAfterTaskId != null || !inputCleared && formalTask.naming_mode === 'post'
      && formalTask.queue_id == null && formalTask.status === 'completed' && formalTask.id === latestSampleId)
  const clearPendingSamples = () => {
    setPreparedRow(null)
    setCaptureQueueId(null)
    setSampleChoice(formalTask?.queue_id == null && formalTask?.naming_mode === 'post' ? 'selected' : 'cleared')
  }
  const nameCounts = new Map<string, number>()
  for (const task of availableTasks) nameCounts.set(task.sample_name, (nameCounts.get(task.sample_name) ?? 0) + 1)
  const insertItemId = pending?.id ?? (!inputCleared && !inputTask?.completed_repeats ? inputTask?.queue_item_id : null)
  const insertBefore = inputQueue && insertItemId ? { queueId: inputQueue.id, itemId: insertItemId } : undefined
  const canEnterNumbers = isSample && canWriteSamples && !busy && !loading && !runningTask
  const openSampleEditor = (insert = false) => {
    // With no selected row the original Insert command opens ordinary number entry.
    setInsertTarget(insert ? insertBefore : undefined)
    setSampleEditorOpen(true)
  }
  const refreshChangedQueue = async (error: unknown, generation: number) => {
    if (!(error instanceof ApiError) || !['queue_selection_changed', 'queue_item_not_found', 'queue_not_found', 'queue_item_already_acquired'].includes(error.code ?? '')) return
    if (generation !== selectionGeneration.current) return
    setPreparedRow(null)
    if (inputTask && inputTask.queue_id !== inputQueue?.id) setSampleChoice('empty')
    try {
      const fresh = await api.acquisitionOptions(token)
      if (generation === selectionGeneration.current) setOptions(fresh)
    } catch (failure) {
      if (generation === selectionGeneration.current) onToast(failure instanceof Error ? failure.message : '刷新待测样品失败')
    }
  }
  const chooseCaptureSample = async (value: string) => {
    if (busy || loading || runningTask || busyRef.current || controlPending.current || !inputTask) return
    if (!value) { setPreparedRow(null); setSampleChoice('empty'); return }
    if (value.startsWith('task:')) {
      const blocked = hardwareLockStore.blockedReason()
      if (blocked) return onToast(blocked)
      const task = availableTasks.find(item => `task:${item.id}` === value)
      if (task) {
        if (selected?.sample_kind !== 'preheat' || task.id !== formalTask?.id) {
          setPreparedRow(null)
          setSampleChoice('selected')
        }
        setAuto(false); autoTask.current = null; setSelected(task)
      }
      return
    }
    const item = pendingSamples.find(item => `queue:${item.id}` === value)
    if (!item || !canWrite || !isSample || !inputQueue) return
    if (inputTask.profile.transport === 'serial' && !canExecute) return onToast('当前账户没有采集执行权限')
    const operation = acquireHardwareOperation({ owner, kind: 'capture_create', profileId: inputTask.device_profile_id }, onToast)
    if (!operation) return
    const generation = ++selectionGeneration.current
    controlPending.current = true
    busyRef.current = true
    setBusy(true)
    try {
      const next = await api.prepareQueuedSample(token, inputTask.id, item)
      if (!hardwareLockStore.completeOperation(operation)) return
      if (generation !== selectionGeneration.current) return
      checkedDraft.current = null
      setPreparedRow(null)
      setTasks(current => updateCaptureTask(current, next)); setSelected(next)
      setSampleChoice('selected')
      onToast('样号已选择，请点击试样摄谱开始本次激发')
    } catch (error) {
      checkedDraft.current = null
      hardwareLockStore.failOperation(operation, error, recovery)
      if (generation === selectionGeneration.current) onToast(error instanceof Error ? error.message : '切换样号失败')
      await refreshChangedQueue(error, generation)
    } finally { controlPending.current = false; busyRef.current = false; setBusy(false) }
  }
  const apply = async (action: 'start' | 'preheat' | 'pause' | 'resume' | 'stop', turnIndex?: number,
    singleTurn = false, intervention?: AcquisitionIntervention) => {
    if (!selected) return
    if ((action === 'start' || action === 'preheat') && runningTask && !(action === 'start' && selected.turns?.awaiting_turn))
      return onToast('当前摄谱尚未结束，请先完成或停止摄谱')
    if (controlPending.current) return onToast('当前采集控制操作尚未完成，请稍后再试')
    const automaticStep = pendingStep.current
    if (busyRef.current && !(automaticStep && ['pause', 'stop'].includes(action)))
      return onToast('当前采集操作尚未完成，请稍后再试')
    if (!canExecute) return onToast('当前账户没有采集执行权限')
    if (action === 'preheat' && !canWrite) return onToast('当前账户没有采集写入权限')
    let target = action === 'start' || action === 'preheat' ? formalTask : selected
    if (!target) return onToast('请先选择正式摄谱任务')
    const queued = action === 'start' ? pending : undefined
    const retry = action === 'start' && canRepeatStopped
    const unnamed = action === 'start' && nextUnnamed
    const newDraft = queued || retry || unnamed || action === 'start' && canContinueEvaporation
    const handoff = hardwareLockStore.getSnapshot().status === 'connected_idle'
      && target.profile.transport === 'serial' && (action === 'start' || action === 'preheat')
    let operation = acquireHardwareOperation(newDraft ? { owner, kind: 'capture_create', profileId: target.device_profile_id }
      : { owner, kind: `capture_${action}`, profileId: target.device_profile_id,
        taskId: runningTask?.active_capture_id ?? target.active_capture_id ?? target.id }, onToast)
    if (!operation) return
    const generation = ++selectionGeneration.current
    if (action === 'pause' || action === 'stop') {
      autoTask.current = null
      setAuto(false)
    }
    controlPending.current = true
    setBusy(true)
    try {
      if (automaticStep) await automaticStep
      if (generation !== selectionGeneration.current || !hardwareLockStore.owns(operation)) {
        hardwareLockStore.completeOperation(operation)
        return
      }
      busyRef.current = true
      checkedDraft.current = null
      if (queued || retry || unnamed) {
        // Keep the preview and the previous plot together until start resolves.
        // Publishing the draft first would briefly reselect the previous number.
        const draft = queued ? await api.prepareQueuedSample(token, target.id, queued)
          : unnamed ? await api.nextUnnamedSample(token, target.id, clearedAfterTaskId) : await api.retestAcquisitionTask(token, target.id)
        if (!hardwareLockStore.completeOperation(operation) || generation !== selectionGeneration.current) return
        const changed = queued ? draft.queue_item_id !== queued.id || draft.queue_id !== queued.queue_id
          || draft.sample_name !== (queued.post_name || queued.pre_name) || draft.repeat_count !== queued.repeats
          : unnamed ? draft.queue_id != null || draft.queue_item_id != null || draft.naming_mode !== 'post' || draft.sample_name !== '' || draft.repeat_count !== 1
            : isSample && (draft.queue_item_id !== target.queue_item_id || draft.sample_name !== target.sample_name
              || draft.repeat_count !== target.repeat_count)
        if (draft.status !== 'draft' || changed || isSample && sampleSessionId(draft) !== sessionId
          || draft.task_kind !== target.task_kind || draft.method_version_id !== target.method_version_id
          || draft.device_profile_id !== target.device_profile_id || draft.profile.transport !== target.profile.transport) {
          setPreparedRow(null)
          setSampleChoice('selected')
          setTasks(current => updateCaptureTask(current, draft))
          setSelected(draft)
          return onToast('任务已变化，未启动摄谱，请核对当前样号和设备')
        }
        target = draft
        if (isSample) turnIndex = draft.turns?.multiple ? 0 : undefined
        operation = acquireHardwareOperation({ owner, kind: 'capture_start', profileId: draft.device_profile_id, taskId: draft.id }, onToast)
        if (!operation) {
          setPreparedRow(null)
          setSampleChoice('selected')
          setTasks(current => updateCaptureTask(current, draft))
          setSelected(draft)
          return
        }
      }
      if (action === 'start' && canContinueEvaporation) {
        const name = nextEvaporationName.name.trim()
        const first = await api.nextEvaporationBand(token, target.id, name)
        const draft = await prepareBandTurn(target, first, singleTurn, id => api.acquisitionTask(token, id))
        if (!hardwareLockStore.completeOperation(operation) || generation !== selectionGeneration.current) return
        setTasks(current => updateCaptureTask(updateCaptureTask(current, first), draft))
        if (!sameCaptureSetup(target, draft) || bandSeries(draft) !== bandSeries(target)
          || draft.task_kind !== 'evaporation' || draft.sample_name !== name) {
          setSelected(draft)
          return onToast('蒸发条件已变化，未启动摄谱，请核对当前任务')
        }
        nextEvaporationName.clear()
        target = draft
        operation = acquireHardwareOperation({ owner, kind: 'capture_start', profileId: draft.device_profile_id, taskId: draft.id }, onToast)
        if (!operation) { setSelected(draft); return }
      }
      const methods = {
        start: api.startAcquisitionTask,
        preheat: api.preheatAcquisitionTask,
        pause: api.pauseAcquisitionTask,
        resume: api.resumeAcquisitionTask,
        stop: api.stopAcquisitionTask
      }

      const continuous = !singleTurn && Boolean(target.turns?.multiple || target.capture_turn?.multiple)
      // A supplied name applies to every pending angle. Keep each retest name unless the operator edits it.
      const bandName = !isSample && canWrite && action === 'start' && target.status === 'draft'
        ? continuousBandOverride(target, continuous,
          bandNameFor(target) !== target.excitation_condition.band_name ? bandNameFor(target) : undefined,
          retry ? formalTask : null) : undefined
      const next = intervention ? await api.interveneAcquisitionTask(token, target.id, intervention)
        : action === 'start' ? await api.startAcquisitionTask(token, target.id, turnIndex, singleTurn, continuous, bandName)
          : await methods[action](token, target.id, turnIndex)
      if (action === 'pause' || action === 'stop') checkCaptureShutdown(next)

      if (!hardwareLockStore.completeOperation(operation, { capture: captureActivity(next), portReleased: handoff })) return
      if (generation !== selectionGeneration.current) return
      if (newDraft) {
        setPreparedRow(null)
        setSampleChoice('selected')
      }
      setSelected(next)
      setTasks(current => updateCaptureTask(current, next))
      const capture = ['start', 'preheat', 'resume'].includes(action)
        && ['countdown', 'pre_excitation', 'burn', 'dark'].includes(next.status)
      autoTask.current = capture ? next.id : null
      setAuto(capture)
    } catch (error) {
      if (operation) hardwareLockStore.failOperation(operation, error, recovery)
      if (generation === selectionGeneration.current)
        onToast(error instanceof Error ? error.message : '采集控制失败')
      if (isSample) await refreshChangedQueue(error, generation)
      await reloadAfterFailure(target.id, generation, action === 'preheat')
    } finally {
      busyRef.current = false
      controlPending.current = false
      setBusy(false)
    }
  }

  const create = async (event: FormEvent) => {
    event.preventDefault()
    if (runningTask) return onToast('当前任务尚未结束，请先完成或停止摄谱')
    if (!canWrite) return onToast('当前账户没有采集写入权限')
    if (!reportInvalidNumericInput(pageRef.current?.querySelector('.acquisition-form') ?? null)) return
    let operation = acquireHardwareOperation({ owner, kind: 'capture_create' }, onToast)
    if (!operation) return
    createFeedback.clear()
    setBusy(true)
    try {
      const fields = new FormData(event.currentTarget as HTMLFormElement)
      const monitoring = {
        anomaly_policy: fields.get('anomaly_policy') as AcquisitionMonitoringOptions['anomaly_policy'],
        retry_limit: Number(fields.get('retry_limit')),
      }
      let next: AcquisitionTask
      if (isSample) {
        try {
          next = await api.createSampleSession(token, taskName, monitoring, undefined, temporarySample)
        } catch (error) {
          if (!(error instanceof ApiError) || error.code !== 'sample_session_number_exists') throw error
          const existingId = (error.details as { task_id?: unknown } | undefined)?.task_id
          if (typeof existingId !== 'number') throw error
          hardwareLockStore.completeOperation(operation)
          if (!await confirm({ title: '摄谱编号已存在', message: '使用该编号创建独立任务？原任务和已保存的谱带会保留。',
            confirmLabel: '创建独立任务', cancelLabel: '返回' })) return
          operation = acquireHardwareOperation({ owner, kind: 'capture_create' }, onToast)
          if (!operation) return
          next = await api.createSampleSession(token, taskName, monitoring, existingId, temporarySample)
        }
      } else {
        next = await api.createEvaporationSession(token, { name: taskName, pre_excitation_seconds: preExcitation,
          sampling_period_seconds: samplingPeriod, frame_count: burnCount, dark_frame_count: darkCount,
          save_conditions: saveExcitation })
      }
      if (!hardwareLockStore.completeOperation(operation)) return
      if (!isSample) { defaultsLoaded.current = false; setSaveExcitation(false) }
      rememberDraftCheck(next)
      if (isSample) {
        setTemporarySample(false)
        setHistoryPage({ offset: 0, search: '', more: false })
      }
      setTaskName('')
      setTasks((current) => [next, ...current])
      setSelected(next)
      setPreparedRow(null)
      setSampleChoice('selected')
      setCaptureQueueId(null)
      onToast('采集任务已创建')
      setCreateOpen(false)
      setScreen('capture')
    } catch (error) {
      checkedDraft.current = null
      if (operation) hardwareLockStore.failOperation(operation, error, recovery)
      createFeedback.report(error, '创建采集任务失败', {
        current_sample_queue_required: 'sample_queue', sample_queue_exhausted: 'sample_queue'
      })
    } finally {
      setBusy(false)
    }
  }

  const form = { create, canWrite, busy: busy || loading || Boolean(runningTask), taskName, setTaskName, errorField: createFeedback.field }
  const openCreate = async () => {
    if (!isSample && screen === 'capture' && formalTask?.capture_turn) {
      setPreExcitation(formalTask.pre_excitation_seconds); setSamplingPeriod(formalTask.sampling_period_seconds)
      setBurnCount(formalTask.burn_frame_count); setDarkCount(formalTask.dark_frame_count)
    } else if (!isSample && !defaultsLoaded.current) {
      setBusy(true)
      try {
        const fresh = await api.acquisitionOptions(token)
        setOptions(fresh)
        const saved = fresh.preliminary_defaults?.evaporation
        if (saved) { setPreExcitation(saved.pre_excitation_seconds); setSamplingPeriod(saved.sampling_period_seconds); setBurnCount(saved.frame_count); setDarkCount(saved.dark_frame_count) }
        defaultsLoaded.current = true
      } catch (error) { onToast(error instanceof Error ? error.message : '读取蒸发激发条件失败'); return }
      finally { setBusy(false) }
    }
    if (!taskName) {
      const methodName = options?.methods.find(item => `${item.method_id}:${item.method_version}` === currentMethodKey)?.name ?? '样品'
      setTaskName(nextTaskName(methodName, tasks))
    }
    createFeedback.clear(); setCreateOpen(true)
  }
  useEffect(() => {
    if (!sampleRequest || sampleRequest === handledRequest.current || !active || !isSample || !options || loading) return
    handledRequest.current = sampleRequest
    if (canWrite && !runningTask && !busy && !sampleEditorOpen && !createOpen && screen === 'tasks') void openCreate()
  }, [sampleRequest, active, isSample, options, loading, canWrite, runningTask, busy, sampleEditorOpen, createOpen, screen, openCreate])
  return (
    <div
      ref={pageRef}
      className={`${embedded ? 'spectroscopy-mode-content' : 'page-content'} sample-acquisition-page refined-page remaining-page`}
      data-testid={`${taskKind}-acquisition-page`} data-stage={screen}
    >
      <PageFileActions target={actionsTarget}>
        {screen === 'capture' ? <>
          {canRetest && !alreadyRetried && <button type="button" className="secondary-button" title="按原条件建立独立草稿，保留原记录，不自动激发"
            disabled={busy || loading || Boolean(runningTask) || retryStop} onClick={retest}>同条件重测</button>}
          {formalTask?.status === 'completed' && canWrite && (!isSample || nextItem && !pending) &&
            <button type="button" className="secondary-button" disabled={busy || loading || Boolean(runningTask)}
              onClick={() => isSample ? void chooseCaptureSample(existingNext ? `task:${existingNext.id}` : `queue:${nextItem?.id}`) : void openCreate()}>
              {isSample ? '下一样品' : '新一轮摄谱'}</button>}
          <button type="button" className="secondary-button" disabled={busy || loading || Boolean(runningTask)}
            title={runningTask ? '请完成或停止摄谱后返回任务列表' : undefined}
            onClick={() => { if (!runningTask && !busy) setScreen('tasks') }}>返回任务列表</button>
        </> : <>
          <button type="button" className="secondary-button" onClick={() => void load(historyPage.offset, historyPage.search)} disabled={loading || busy}>
            <RefreshCw size={15} className={loading ? 'spin' : ''} />刷新
          </button>
          <button type="button" className="primary-button" disabled={!canWrite || busy || loading || Boolean(runningTask)}
            onClick={openCreate}>新建任务</button>
        </>}
      </PageFileActions>
      <SpectroscopyTaskDialog open={createOpen} title={isSample ? '样品摄谱' : '蒸发曲线摄谱'} busy={busy || loading}
        feedback={createFeedback} onCancel={() => setCreateOpen(false)} actions={<>
          {isSample && canWriteSamples && onOpenSamples && createFeedback.failure?.fields.includes('sample_queue') &&
            <button type="button" className="secondary-button" disabled={form.busy}
              onClick={() => { setInsertTarget(undefined); setSampleEditorOpen(true) }}>预录样号</button>}
          <button type="submit" form={createFormId} className="primary-button"
            disabled={!canWrite || form.busy || !taskName.trim()}>确定</button>
        </>}>
        {isSample ? <SampleAcquisitionForm {...form} temporary={temporarySample} onTemporary={setTemporarySample} formId={createFormId} hideSubmit /> : <EvaporationAcquisitionForm formId={createFormId} create={create} errorField={createFeedback.field} disabled={form.busy || !canWrite}
          name={taskName} onName={setTaskName} saveConditions={saveExcitation} onSaveConditions={setSaveExcitation}
          conditions={{ pre_excitation_seconds: preExcitation, sampling_period_seconds: samplingPeriod, frame_count: burnCount, dark_frame_count: darkCount }}
          onCondition={(key, value) => { if (key === 'pre_excitation_seconds') setPreExcitation(value); else if (key === 'sampling_period_seconds') setSamplingPeriod(value); else if (key === 'frame_count') setBurnCount(value); else setDarkCount(value) }} />}
      </SpectroscopyTaskDialog>
      <SpectroscopyTaskDialog open={sampleEditorOpen} title="预录样号" busy={sampleEditorBusy} dismissLabel="关闭" onCancel={() => {
        setSampleEditorOpen(false)
        void api.acquisitionOptions(token).then(setOptions).catch(error => onToast(error instanceof Error ? error.message : '刷新样号失败'))
      }} actions={<span ref={setSampleEditorActions} />}>
        {sampleEditorOpen && canWriteSamples && <SampleQueuePage insertion={insertTarget} token={token} onToast={onToast}
          onBusyChange={setSampleEditorBusy} confirmation={{
            target: sampleEditorActions,
            onConfirm: queue => {
              setOptions(current => current ? { ...current, queues: [...current.queues.filter(item => item.id !== queue.id), queue] } : current)
              if (createOpen) {
                if (queue.items.some(item => !item.spectrum_hash && item.repeats > 0)) createFeedback.clear()
                else createFeedback.show('这张样号表没有待测样品，请补录样号', ['sample_queue'])
                setSampleEditorOpen(false)
                return
              }
              setCaptureQueueId(queue.id)
              const anchor = queue.items.findIndex(item => item.id === insertTarget?.itemId)
              const before = new Set(inputQueue?.items.map(item => item.id))
              const row = anchor >= 0
                ? queue.items.find((item, index) => index <= anchor && (index === anchor || !before.has(item.id))
                  && !item.spectrum_hash && item.repeats > 0)
                : queue.items.find(item => !item.spectrum_hash && item.repeats > 0)
              const existing = row && tasks.find(task => task.queue_id === queue.id && task.queue_item_id === row.id
                && (!sessionId || sampleSessionId(task) === sessionId)
                && task.sample_kind !== 'preheat' && task.method_id === inputTask?.method_id && task.method_version === inputTask?.method_version)
              if (existing) {
                setPreparedRow(null)
                setSelected(existing)
                setSampleChoice('selected')
              } else if (isSample && inputTask && row && canWrite && canExecute) {
                setPreparedRow({ sourceId: inputTask.id, row })
                setSampleChoice('selected')
              } else {
                setPreparedRow(null)
                setSampleChoice('empty')
              }
              setSampleEditorOpen(false)
            },
          }} />}
      </SpectroscopyTaskDialog>
      {screen === 'tasks' && <SpectroscopyTaskList title={title} busy={busy || loading} runningId={runningTask?.id}
        history={isSample ? { ...historyPage, load } : undefined}
        tasks={groupedCaptureTasks(tasks.filter(item => item.sample_kind !== 'preheat')).map(item => ({ id: item.id, name: item.name,
          ...captureTaskPresentation(item, `${item.sample_name || (isSample ? '未命名样品' : '蒸发实验')} · ${item.completed_repeats}/${item.repeat_count} 重复`, tasks),
          completed: item.capture_turns?.length ? item.capture_turns.every(turn => turn.status === 'completed') : item.status === 'completed' }))}
        onView={onViewSpectra ? id => {
          const turn = tasks.find(task => task.id === id)?.capture_turn
          onViewSpectra(!isSample && turn?.multiple && turn.group ? `evaporation:${turn.group}` : `task:${id}`)
        } : undefined}
        onDelete={canWrite ? deleteTask : undefined}
        onChoose={id => {
          const task = tasks.find(item => item.id === id)
          if (task && !busy && (!runningTask || runningTask.id === id)) {
            const operation = acquireHardwareOperation({ owner, kind: 'capture_choose', taskId: task.id,
              profileId: ['draft', 'between_repeats'].includes(task.status) && !task.position_controlled
                ? task.device_profile_id : undefined }, onToast)
            if (!operation) return
            setBusy(true)
            void (async () => {
              try {
                const sessionId = sampleSessionId(task)
                if (isSample && sessionId && (historyPage.more || historyPage.offset || historyPage.search)) {
                  const members = (await acquisitionHistory(token, 'sample', 0, '', { sampleSessionId: sessionId })).tasks
                  if (!hardwareLockStore.owns(operation)) return
                  const ids = new Set(members.map(member => member.id))
                  setTasks(current => [...members, ...current.filter(item => !ids.has(item.id))])
                }
                const checked = checkedDraft.current
                const recent = checked?.id === task.id && checked.profile === task.device_profile_id
                  && task.status === 'draft' && Date.now() - checked.at < 60_000
                if (!recent) {
                  checkedDraft.current = null
                  if (canExecute && ['draft','between_repeats'].includes(task.status) && !task.position_controlled) {
                    await ensureCaptureConnection(token, task.device_profile_id, task.profile.transport, 'acquisition', operation)
                    if (hardwareLockStore.owns(operation)) rememberDraftCheck(task)
                  }
                }
                if (!hardwareLockStore.completeOperation(operation)) return
                setSelected(task); setScreen('capture')
              } catch (error) {
                hardwareLockStore.failOperation(operation, error, recovery)
                onToast(error instanceof Error ? error.message : '仪器连接检查失败')
              }
              finally { setBusy(false) }
            })()
          }
        }} />}
      <main className="sample-acquisition-main spectroscopy-capture-page" data-capture-screen hidden={screen !== 'capture'}>
          <SampleAcquisitionMonitor
            recordTasks={isSample ? sampleRecords : evaporationRecords} recordQueue={inputQueue}
            active={active && screen === 'capture'} sampleMode={isSample} canWriteSamples={canWriteSamples}
            token={token} canExport={canExport} canReadSpectra={canReadSpectra} canReadMethods={canReadMethods} onToast={onToast} finish={() => setScreen('tasks')}
            formalTask={formalTask} hasQueuedSample={Boolean(pending || nextUnnamed || canRepeatStopped || canContinueEvaporation)}
            onChooseTurnTask={id => void chooseEvaporationTurn(id)} onShowFormalTask={() => { if (formalTask) void chooseCaptureSample(`task:${formalTask.id}`) }}
            sampleInput={<>
              <label><span>{isSample ? pending ? '待测样号:' : '样品编号:' : '蒸发谱带名:'}</span>
                {!isSample ? <PreliminaryBandInput label="蒸发谱带名" ready={canContinueEvaporation && !busy}
                  editable={!busy && !loading && !runningTask && canWrite && canExecute && (canContinueEvaporation || formalTask?.status === 'draft')}
                  value={canContinueEvaporation ? nextEvaporationName.name
                    : formalTask?.status === 'draft' && canWrite ? bandNameFor(formalTask) : formalTask?.sample_name ?? ''}
                  onChange={name => {
                    if (canContinueEvaporation) nextEvaporationName.change(name)
                    else if (formalTask) setBandDrafts({ ...bandDrafts, [formalTask.id]: name })
                  }} />
                  : <select aria-label="样品编号" value={inputValue} title={pending ? '核对待测样号并装样，点击试样摄谱开始'
                    : nextUnnamed ? '点击试样摄谱采集临时样品，可在摄谱后补录样号' : undefined}
                  disabled={busy || loading || Boolean(runningTask)} onChange={event => void chooseCaptureSample(event.target.value)}>
                  <option value="">{clearedAfterTaskId && nextUnnamed ? '临时样品' : ''}</option>
                  {availableTasks.map(item => <option key={item.id} value={`task:${item.id}`}>
                    {item.sample_name || (item.naming_mode === 'post' ? '临时样品' : '空样')}
                    {(nameCounts.get(item.sample_name) ?? 0) > 1 ? ` · ${stateLabel[item.status] ?? item.status} #${item.id}` : ''}
                  </option>)}
                  {pendingSamples.length > 0 && <optgroup label="待测样品">{pendingSamples.map(item => <option key={item.id}
                    value={`queue:${item.id}`} disabled={!canWrite}>{item.post_name || item.pre_name || '空样'}</option>)}</optgroup>}
                </select>}
              </label>
              {isSample && <label><span>重复摄谱:</span><input aria-label="重复摄谱" readOnly value={pending?.repeats ?? (!inputCleared ? inputTask?.repeat_count ?? 1 : 1)} /></label>}
            </>}
            canFinish={!busy && !loading && !runningTask}
            inputToolbar={<>
              <SampleInputToolButton icon="input-samples" label="录入样品编号"
                disabled={!canEnterNumbers || !onOpenSamples} onClick={() => openSampleEditor()} />
              <SampleInputToolButton icon="insert-sample" label="插入样品"
                disabled={!canEnterNumbers || !insertBefore && !onOpenSamples} onClick={() => openSampleEditor(true)} />
              <SampleInputToolButton icon="clear-samples" label="清除待测样号"
                disabled={!isSample || busy || loading || Boolean(runningTask)} onClick={clearPendingSamples} />
            </>}
            selected={selected}
            apply={apply}
            intervene={decision => apply(decision.action === 'stop' ? 'stop' : 'resume', undefined, false, decision)}
            busy={busy}
            canExecute={canExecute && (!runningTask || selected?.id === runningTask.id)}
            canStart={Boolean(canContinueEvaporation || canRepeatStopped || nextUnnamed || pending && !runningTask || !preview && !inputCleared && formalTask && formalTask.sample_kind !== 'preheat' &&
              (formalTask.status === 'paused' && formalTask.turns?.awaiting_turn || !runningTask && ['draft', 'between_repeats'].includes(formalTask.status)))}
            canPreheat={canWrite && Boolean(selected && ['draft', 'between_repeats', 'completed', 'failed', 'stopped'].includes(selected.status))}
            progressLabel={progressLabel}
            ccdIndex={ccdIndex}
            setCcdIndex={setCcdIndex}
            selectedCcd={selectedCcd}
            selectedPoints={selectedPoints}
          />
        </main>

    </div>
  )
}
