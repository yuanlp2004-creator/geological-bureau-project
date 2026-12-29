import { useEffect, useRef, useState } from 'react'
import { api, type AcquisitionTask } from '../../api'
import { ApiError } from '../../api/client'
import { repeatNotices, SampleNumber } from '../../components/SampleCompensation'
import type { SampleQueue, SampleQueueItem } from '../../api/sampleQueues'
import { acquireHardwareOperation, hardwareLockStore } from '../../stores/hardwareLockStore'
import { stateLabel, type Props } from './acquisitionView'
import type { useAcquisitionHistory } from './useAcquisitionHistory'
import type { useCaptureFormFeedback } from './captureConnection'
import { sampleRecordTasks, sampleSessionId } from './captureRecords'
import { updateCaptureTask } from './CaptureTurnPages'
import { SpectroscopyTaskDialog } from './SpectroscopyTaskDialog'
import { SampleInputToolButton } from './SampleInputToolButton'
import { useConfirmation } from '../../components/ActionConfirmation'
import { discardSampleEntry, SampleQueuePage } from '../sampleQueues/SampleQueuePage'

function nextQueuedSample(queue: SampleQueue | undefined, task: AcquisitionTask | null | undefined) {
  if (!queue || !task || queue.id !== task.queue_id) return
  const current = queue.items.findIndex(item => item.id === task.queue_item_id)
  if (current < 0) return
  // Only the queue's resume task may supply the next row. An older batch can
  // still be opened to review its own spectra without silently appending to it.
  if (task.queue_progress) {
    const { resume_task_id, next_item_id } = task.queue_progress
    if (resume_task_id !== task.id || next_item_id == null || next_item_id === task.queue_item_id) return
    return queue.items.find(item => item.id === next_item_id && !item.spectrum_hash && item.repeats > 0)
  }
  return queue.items.find((item, index) => index > current && !item.spectrum_hash && item.repeats > 0)
}

type SampleOptions = Props & {
  history: ReturnType<typeof useAcquisitionHistory>
  screen: 'tasks' | 'capture'
  formalTask?: AcquisitionTask | null
  active: boolean
  canWriteSamples: boolean
  onOpenSamples?: () => void
  busy: boolean
  setBusy: (busy: boolean) => void
  occupied: () => boolean
  runningTask?: AcquisitionTask
  retryStop: boolean
  canRetest: boolean
  createOpen: boolean
  createFeedback: ReturnType<typeof useCaptureFormFeedback>
}

export function useSampleSelection({ token, history, screen, formalTask, active, canWriteSamples, canExecute,
  canWrite, busy, setBusy, occupied, runningTask, retryStop, canRetest, onToast, onOpenSamples,
  createOpen, createFeedback }: SampleOptions) {
  const { owner, recovery, selected, setSelected, tasks, setTasks, options, setOptions, checkedDraft, loading, selectionGeneration } = history
  const isSample = owner === 'sample-acquisition'
  const [sampleEditorOpen, setSampleEditorOpen] = useState(false)
  const [sampleEditorBusy, setSampleEditorBusy] = useState(false)
  const [pendingEntry, setPendingEntry] = useState(false)
  const confirm = useConfirmation()
  const [sampleEditorActions, setSampleEditorActions] = useState<HTMLSpanElement | null>(null)
  // An invalidated queue choice must never silently turn into an unnamed shot.
  const [sampleChoice, setSampleChoice] = useState<'selected' | 'empty' | 'cleared'>('selected')
  const inputCleared = sampleChoice !== 'selected'
  const [captureQueueId, setCaptureQueueId] = useState<number | null>(null)
  const [preparedRow, setPreparedRow] = useState<{ sourceId: number; row: SampleQueueItem } | null>(null)
  const [insertTarget, setInsertTarget] = useState<{ queueId: number; itemId: number }>()
  useEffect(() => { if (screen === 'tasks') { setSampleChoice('selected'); setCaptureQueueId(null); setPreparedRow(null) } }, [screen])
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
      else onToast(queue.items.some(item => !item.spectrum_hash && item.repeats > 0)
        ? '队列还有未完成的样品，请返回任务列表核对' : '已到样品编号表尾部')
    }).catch((error) => { if (live) onToast(error instanceof Error ? error.message : '刷新待测样品失败') })
    return () => { live = false }
  }, [selected?.id, selected?.status, selected?.queue_id, selected?.queue_item_id, selected?.active_capture_id,
    selected?.completed_repeats, selected?.repeat_count, selected?.result_sha256, isSample, active, screen, canWrite,
    canExecute, inputCleared, sampleEditorOpen, token, onToast])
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
  const sampleReady = isSample && !inputCleared && selected?.sample_kind !== 'preheat'
    && Boolean(pending || !preview && inputTask?.status === 'draft' && inputTask.queue_item_id != null)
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
  const queueRefresh = useRef(0)
  const openSampleEditor = (insert = false) => {
    // The same capture task can remain selected across several queue choices.
    queueRefresh.current++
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
    if (busy || loading || runningTask || occupied() || !inputTask) return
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
        setSelected(task)
      }
      return
    }
    const item = pendingSamples.find(item => `queue:${item.id}` === value)
    if (!item || !canWrite || !isSample || !inputQueue) return
    if (inputTask.profile.transport === 'serial' && !canExecute) return onToast('当前账户没有采集执行权限')
    const operation = acquireHardwareOperation({ owner, kind: 'capture_create', profileId: inputTask.device_profile_id }, onToast)
    if (!operation) return
    const generation = ++selectionGeneration.current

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
    } finally { setBusy(false) }
  }

  function selectDraft() {
    setPreparedRow(null)
    setSampleChoice('selected')
  }
  function restoreTask(task: AcquisitionTask, queue?: SampleQueue) {
    setSampleChoice('selected')
    setCaptureQueueId(null)
    const acquired = task.status === 'completed' && task.active_capture_id == null
      && task.completed_repeats === task.repeat_count && task.result_sha256 && queue?.items.some(item =>
        item.id === task.queue_item_id && item.spectrum_hash === task.result_sha256)
    const pending = acquired ? nextQueuedSample(queue, task) : undefined
    setPreparedRow(pending ? { sourceId: task.id, row: pending } : null)
  }
  function reset() {
    selectDraft()
    setCaptureQueueId(null)
  }
  const editor = (
    <SpectroscopyTaskDialog open={sampleEditorOpen} title="预录样号" busy={sampleEditorBusy} dismissLabel="关闭" onCancel={async () => {
      if (pendingEntry && !await confirm(discardSampleEntry)) return
      setSampleEditorOpen(false)
      const generation = selectionGeneration.current
      const request = ++queueRefresh.current
      const valid = () => generation === selectionGeneration.current && request === queueRefresh.current
      void api.acquisitionOptions(token).then(fresh => {
        if (valid()) setOptions(fresh)
      }).catch(error => {
        if (valid()) onToast(error instanceof Error ? error.message : '刷新样号失败')
      })
    }} actions={<span ref={setSampleEditorActions} />}>
      {sampleEditorOpen && canWriteSamples && <SampleQueuePage insertion={insertTarget} token={token} onToast={onToast}
        onBusyChange={setSampleEditorBusy} onPendingChange={setPendingEntry} confirmation={{
          target: sampleEditorActions,
          onConfirm: queue => {
            setOptions(current => current ? { ...current, queues: [...current.queues.filter(item => item.id !== queue.id), queue] } : current)
            if (createOpen) {
              if (queue.items.some(item => !item.spectrum_hash && item.repeats > 0)) createFeedback.clear()
              else createFeedback.show('这张样号表没有待测样品，请补录样号', ['sample_queue'])
              setSampleEditorOpen(false)
              return
            }
            // An explicit queue choice supersedes any pending automatic advance after a completed run.
            advancingTask.current = null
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
  )
  const input = <>
    <label><span>{sampleReady ? '待测样号:' : <SampleNumber notice={!inputCleared && inputTask
      ? repeatNotices(inputTask.samples) : undefined}>样品编号:</SampleNumber>}</span>
      <select aria-label="样品编号" value={inputValue} title={pending ? '核对待测样号并装样，点击试样摄谱开始'
          : nextUnnamed ? '点击试样摄谱采集临时样品，可在摄谱后补录样号' : undefined}
        disabled={busy || loading || Boolean(runningTask)} onChange={event => void chooseCaptureSample(event.target.value)}>
        <option value="">{clearedAfterTaskId && nextUnnamed ? '临时样品' : ''}</option>
        {availableTasks.map(item => <option key={item.id} value={`task:${item.id}`}>
          {item.sample_name || (item.naming_mode === 'post' ? '临时样品' : '空样')}
          {(nameCounts.get(item.sample_name) ?? 0) > 1 ? ` · ${stateLabel[item.status] ?? item.status} #${item.id}` : ''}
        </option>)}
        {pendingSamples.length > 0 && <optgroup label="待测样品">{pendingSamples.map(item => <option key={item.id}
          value={`queue:${item.id}`} disabled={!canWrite}>{item.post_name || item.pre_name || '空样'}</option>)}</optgroup>}
      </select>
    </label>
    <label><span>重复摄谱:</span><input aria-label="重复摄谱" readOnly
      value={pending?.repeats ?? (!inputCleared ? inputTask?.repeat_count ?? 1 : 1)} /></label>
  </>
  const toolbar = <>
  <SampleInputToolButton icon="input-samples" label="录入样品编号"
    disabled={!canEnterNumbers || !onOpenSamples} onClick={() => openSampleEditor()} />
  <SampleInputToolButton icon="insert-sample" label="插入样品"
    disabled={!canEnterNumbers || !insertBefore && !onOpenSamples} onClick={() => openSampleEditor(true)} />
  <SampleInputToolButton icon="clear-samples" label="清除待测样号"
    disabled={busy || loading || Boolean(runningTask)} onClick={clearPendingSamples} />
  </>

  return {
    input, toolbar, editor, sampleEditorBusy, sampleEditorOpen, openSampleEditor, inputQueue, sampleRecords,
    canRepeatStopped, pending, sampleReady, nextUnnamed, nextItem, existingNext, preview, inputCleared, clearedAfterTaskId,
    sessionId, alreadyRetried, reset, selectDraft, restoreTask, refreshChangedQueue, chooseCaptureSample
  }
}
