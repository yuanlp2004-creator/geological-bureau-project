import { useCaptureFormFeedback, useRunningCapture } from './captureConnection'
import { groupedCaptureTasks } from './CaptureTurnPages'
import { RefreshCw } from 'lucide-react'
import { useEffect, useId, useLayoutEffect, useRef, useState, type FormEvent } from 'react'
import { api, type AcquisitionTask } from '../../api'
import { ApiError } from '../../api/client'
import type { AcquisitionIntervention, AcquisitionMonitoringOptions } from '../../api/acquisition'
import { reportInvalidNumericInput } from '../../components/NumericInput'
import { useConfirmation } from '../../components/ActionConfirmation'
import { PageFileActions } from '../../components/PageFileActions'
import { EMPTY_POINTS, Props } from './acquisitionView'
import type { ManageSamples } from '../../components/useSampleManagement'
import { acquisitionHistory, taskPageSize } from './acquisitionHistory'
import { sampleSessionId } from './captureRecords'
import { SampleAcquisitionForm } from './SampleAcquisitionForm'
import { EvaporationAcquisitionForm } from './EvaporationAcquisitionForm'
import { useCompletedBandTurns, usePreliminaryBand } from './PreliminaryBand'
import { bandSeries, captureInterrupted, completedBand, prepareBandDraft, sameCaptureSetup, type CaptureAction } from './captureWorkflow'
import { useAcquisitionHistory } from './useAcquisitionHistory'
import { useSampleSelection } from './useSampleSelection'
import { useCaptureRun } from './useCaptureRun'
import { usePreliminaryConditions } from './usePreliminaryConditions'
import { SampleAcquisitionMonitor } from './SampleAcquisitionMonitor'
import { useSpectroscopySession, type SpectroscopyMode } from './spectroscopySession'
import { SpectroscopyTaskDialog } from './SpectroscopyTaskDialog'
import { acquisitionTaskRow, SpectroscopyTaskList } from './SpectroscopyTaskList'
import { acquireHardwareOperation, hardwareLockStore, useHardwareStopRetry } from '../../stores/hardwareLockStore'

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

export function AcquisitionWorkspace({ token, canWrite, canExecute, onToast, taskKind, actionsTarget, onCaptureChange, canExport = false, canReadSpectra = false, canReadAnalysis = false, canReadMethods = false, canWriteSamples = false, onOpenSamples, onViewSpectra, currentMethodKey, sampleRequest, active = true }: Props & {
  sampleRequest?: number
  taskKind: AcquisitionTask['task_kind']
  actionsTarget?: HTMLElement | null
  onCaptureChange?: (mode: SpectroscopyMode, capture: boolean) => void
  canExport?: boolean
  canReadSpectra?: boolean
  canReadAnalysis?: boolean
  canReadMethods?: boolean
  canWriteSamples?: boolean
  onOpenSamples?: () => void
  onViewSpectra?: (group: string) => void
  currentMethodKey?: string
  active?: boolean
}) {
  const isSample = taskKind === 'sample'
  const confirm = useConfirmation()
  const handledRequest = useRef<number | undefined>(undefined)
  const [screen, setScreen] = useState<'tasks' | 'capture'>('tasks')
  const [createOpen, setCreateOpen] = useState(false)
  const createFormId = useId()
  useLayoutEffect(() => {
    onCaptureChange?.(isSample ? 'sample-acquisition' : 'evaporation-acquisition', screen === 'capture')
  }, [isSample, screen, onCaptureChange])

  const createFeedback = useCaptureFormFeedback()
  const [busy, setBusy] = useState(false)
  const pageRef = useRef<HTMLDivElement>(null)
  const [taskName, setTaskName] = useState('')
  const [temporarySample, setTemporarySample] = useState(false)
  const [ccdIndex, setCcdIndex] = useState(0)
  const preliminary = usePreliminaryConditions()
  const history = useAcquisitionHistory(token, taskKind, active, screen, preliminary.initialize, onToast)
  const { owner, title, options, setOptions, load, loading, selected, setSelected, tasks, setTasks, historyPage,
    setHistoryPage, checkedDraft, rememberDraftCheck, recovery, reloadAfterFailure, selectionGeneration } = history
  const runningTask = useRunningCapture(owner, tasks)
  const formalTask = selected?.sample_kind === 'preheat'
    ? tasks.find((task) => task.id === selected.excitation_condition.preheat_source_task_id)
    : selected
  const retryStop = useHardwareStopRetry(owner, selected?.active_capture_id ?? selected?.id)
  const evaporationSeries = !isSample && bandSeries(formalTask)
  const evaporationRecords = evaporationSeries ? tasks.filter(item => item.task_kind === 'evaporation'
    && item.sample_kind !== 'preheat' && item.status === 'completed' && !item.discarded_at
    && bandSeries(item) === evaporationSeries && item.capture_turn?.turn_index === formalTask?.capture_turn?.turn_index) : []
  useCompletedBandTurns(token, !isSample && screen === 'capture' ? formalTask : null, api.acquisitionTask, setTasks, onToast)

  const canContinueEvaporation = !isSample && canWrite && canExecute && !runningTask && !retryStop
    && !loading && completedBand(formalTask)
  const band = usePreliminaryBand(formalTask, canContinueEvaporation, canWrite)
  const canRetest = Boolean(canWrite && selected?.sample_kind !== 'preheat' && formalTask && captureInterrupted(formalTask))
  const canRestartRepeats = canWrite && isSample && selected?.sample_kind !== 'preheat'
    && formalTask?.status === 'between_repeats' && formalTask.queue_item_id != null
  const run = useCaptureRun<AcquisitionTask>({
    token, active, canExecute, canWrite, selected, setSelected, setTasks, runningTask, recovery, generation: selectionGeneration,
    busy, setBusy, onToast, read: id => api.acquisitionTask(token, id, true), step: id => api.stepAcquisitionTask(token, id),
    async recover(id, epoch, action, error) {
      if (isSample && action !== 'step') await sample.refreshChangedQueue(error, epoch)
      const next = await reloadAfterFailure(id, epoch, action === 'preheat')
      if (next?.id === id && next.queue_id == null && next.naming_mode === 'post') sample.selectDraft()
    }
  })
  const sample = useSampleSelection({ history, token, screen, formalTask, active, canWriteSamples, canExecute,
    canWrite, busy, setBusy, occupied: run.occupied, runningTask, retryStop, canRetest, onToast, onOpenSamples,
    createOpen, createFeedback })
  const { sampleEditorBusy, sampleEditorOpen, inputQueue, sampleRecords, canRepeatStopped, pending, nextUnnamed, nextItem,
    existingNext, preview, inputCleared, clearedAfterTaskId, sessionId, alreadyRetried, chooseCaptureSample } = sample
  const embedded = useSpectroscopySession(owner,
    runningTask ? `${title}任务“${runningTask.name}”尚未结束，请完成或停止后切换摄谱方式。`
      : busy || loading || sampleEditorBusy ? `${title}操作尚未完成，请稍后切换摄谱方式。` : null)
  useEffect(() => {
    if (!runningTask) return
    setSelected(current => current?.id === runningTask.id ? current : runningTask)
    setScreen('capture')
    setCreateOpen(false)
  }, [runningTask, selected?.id])

  const manageSamples: ManageSamples = async change => {
    if (!selected || !isSample || !canWrite || run.occupied() || busy || loading || runningTask || retryStop) {
      throw new Error('当前摄谱任务尚未结束，无法修改样品列表')
    }
    const ticket = selectionGeneration.current
    setBusy(true)
    try {
      await api.manageSamples(token, change)
      if (ticket !== selectionGeneration.current) return
      const session = sampleSessionId(selected)
      const [detail, members] = await Promise.all([
        api.acquisitionTask(token, selected.id, true),
        session ? acquisitionHistory(token, 'sample', 0, '', { sampleSessionId: session }).then(result => result.tasks)
          : Promise.all(sampleRecords.filter(task => task.id !== selected.id).map(task => api.acquisitionTask(token, task.id)))
      ]).catch(() => { throw new Error('样品列表已保存，刷新失败，请重新打开工作台') })
      if (ticket !== selectionGeneration.current) return
      const refreshed = new Map(members.map(task => [task.id, task]))
      refreshed.set(detail.id, detail)
      setTasks(current => current.map(item => refreshed.get(item.id) ?? item))
      setSelected(detail)
      onToast(change.remove_id ? '已删除所选样品，原始文件和历史分析已保留' : '样品顺序已保存')
    } finally { setBusy(false) }
  }

  const deleteTask = async (id: number) => {
    const task = tasks.find(item => item.id === id)
    if (!task || !canWrite || run.occupied() || busy || loading || runningTask) throw new Error('当前摄谱任务无法删除')
    setBusy(true)
    try {
      await api.deleteAcquisitionTask(token, id)
      const removed = new Set([id, ...(task.capture_turns?.map(turn => turn.id) ?? [])])
      setTasks(current => current.filter(task => !removed.has(task.id)))
      setSelected(current => current && removed.has(current.id) ? null : current)
      onToast(`${title}任务已删除`)
      const { queue, offset, search } = historyPage
      if (queue && tasks.length === 1 && !offset && !search) await load(queue.returnOffset, queue.returnSearch)
      else await load(tasks.length === 1 && offset ? offset - taskPageSize : offset, search, queue)
    } finally {
      setBusy(false)
    }
  }

  const selectedCcd =
    selected?.last_event?.ccds.find((item) => item.ccd_index === ccdIndex) ?? selected?.last_event?.ccds[0]

  const selectedPoints = selectedCcd?.points ?? EMPTY_POINTS

  const retest = async () => {
    if (!formalTask || !(canRetest || canRestartRepeats) || busy || loading || runningTask || retryStop || run.occupied()) return
    if (canRestartRepeats && !await confirm({ title: '结束本次重复并重测',
      message: `将保留「${formalTask.sample_name}」已完成的 ${formalTask.completed_repeats} 次记录，结束原任务。新任务从第 1 次开始，不会自动激发。`,
      confirmLabel: '结束并重测', cancelLabel: '保留续测' })) return
    const operation = acquireHardwareOperation({ owner, kind: 'capture_create' }, onToast)
    if (!operation) return
    const generation = ++selectionGeneration.current
    setBusy(true)
    checkedDraft.current = null
    try {
      const next = await api.retestAcquisitionTask(token, formalTask.id)
      if (!hardwareLockStore.completeOperation(operation) || generation !== selectionGeneration.current) return
      setTasks(current => [next, ...current.map(item => canRestartRepeats && item.id === formalTask.id
        ? { ...item, status: 'stopped' as const } : item)])
      setSelected(next)
      sample.reset()
      onToast('已创建独立重测任务，请核对后点击试样摄谱')
    } catch (error) {
      hardwareLockStore.failOperation(operation, error, recovery)
      if (generation === selectionGeneration.current) onToast(error instanceof Error ? error.message : '创建重测任务失败')
      await reloadAfterFailure(formalTask.id, generation)
    } finally {
      setBusy(false)
    }
  }
  const chooseEvaporationTurn = (id: number) => {
    if (busy || loading || runningTask) return
    return run.choose({ id, read: () => api.acquisitionTask(token, id, true), accept: run.applyTask })
  }
  const chooseTask = (id: number) => {
    const task = tasks.find(item => item.id === id)
    if (!task || busy || loading || runningTask && runningTask.id !== id) return
    let members: AcquisitionTask[] = []
    let freshOptions: typeof options = null
    return run.choose({
      id, profileId: !isSample && ['draft', 'between_repeats'].includes(task.status) && !task.position_controlled ? task.device_profile_id : undefined,
      async read() {
        if (!isSample) return task
        const [detail, session, fresh] = await Promise.all([
          api.acquisitionTask(token, id, true), history.sessionMembers(task),
          task.queue_id != null ? api.acquisitionOptions(token) : null
        ])
        members = session
        freshOptions = fresh
        return detail
      },
      check: isSample ? undefined : history.needsConnection,
      checked: rememberDraftCheck,
      accept(current) {
        if (isSample) {
          const resumeId = current.queue_progress?.resume_task_id
          if (!historyPage.queue && task.queue_progress?.resume_task_id === id && resumeId !== id) {
            onToast('队列进度已变化，正在刷新列表，请重新选择继续摄谱')
            void load(historyPage.offset, historyPage.search)
            return
          }
          const restored = new Map(members.map(member => [member.id, member]))
          restored.set(current.id, current)
          setTasks(previous => [...restored.values(), ...previous.filter(item => !restored.has(item.id))])
          if (freshOptions) setOptions(freshOptions)
          sample.restoreTask(current, freshOptions?.queues.find(queue => queue.id === current.queue_id))
        }
        setSelected(current)
        setScreen('capture')
      }
    })
  }

  const apply = async (action: CaptureAction, turnIndex?: number, singleTurn = false, intervention?: AcquisitionIntervention) => {
    if (!selected) return
    const target = action === 'start' || action === 'preheat' ? formalTask : selected
    if (!target) return onToast('请先选择正式摄谱任务')
    const queued = action === 'start' ? pending : undefined
    const retry = action === 'start' && canRepeatStopped
    const unnamed = action === 'start' && nextUnnamed
    const continuing = action === 'start' && canContinueEvaporation
    const prepare = async () => {
      if (continuing || retry && !isSample) {
        const first = retry ? await api.retestAcquisitionTask(token, target.id)
          : await api.nextEvaporationBand(token, target.id, band.name)
        return prepareBandDraft(target, first, singleTurn, id => api.acquisitionTask(token, id), retry ? undefined : band.name, '蒸发')
      }
      // Preserve the old plot and sample preview together until the start response arrives.
      const draft = queued ? await api.prepareQueuedSample(token, target.id, queued)
        : unnamed ? await api.nextUnnamedSample(token, target.id, clearedAfterTaskId) : await api.retestAcquisitionTask(token, target.id)
      const changed = queued ? draft.queue_item_id !== queued.id || draft.queue_id !== queued.queue_id
        || draft.sample_name !== (queued.post_name || queued.pre_name) || draft.repeat_count !== queued.repeats
        : unnamed ? draft.queue_id != null || draft.queue_item_id != null || draft.naming_mode !== 'post' || draft.sample_name !== '' || draft.repeat_count !== 1
          : draft.queue_item_id !== target.queue_item_id || draft.sample_name !== target.sample_name
            || draft.repeat_count !== target.repeat_count
      const valid = !changed && sameCaptureSetup(target, draft) && sampleSessionId(draft) === sessionId
      turnIndex = draft.turns?.multiple ? 0 : undefined
      return { draft, mismatch: valid ? undefined : '任务已变化，未启动摄谱，请核对当前样号和设备' }
    }
    checkedDraft.current = null
    await run.control({
      action, target, prepare: queued || retry || unnamed || continuing ? prepare : undefined,
      onPrepared: continuing ? band.clear : undefined,
      onDraftSelected: sample.selectDraft,
      execute(task) {
        if (intervention) return api.interveneAcquisitionTask(token, task.id, intervention)
        if (action === 'start') {
          const continuous = !singleTurn && Boolean(task.turns?.multiple || task.capture_turn?.multiple)
          const name = isSample ? undefined : band.override(task, continuous, Boolean(retry))
          return api.startAcquisitionTask(token, task.id, turnIndex, singleTurn, continuous, name)
        }
        if (action === 'preheat') return api.preheatAcquisitionTask(token, task.id, turnIndex)
        if (action === 'pause') return api.pauseAcquisitionTask(token, task.id)
        if (action === 'resume') return api.resumeAcquisitionTask(token, task.id)
        return api.stopAcquisitionTask(token, task.id)
      }
    })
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
      const policy = fields.get('anomaly_policy') as AcquisitionMonitoringOptions['anomaly_policy']
      const monitoring = {
        anomaly_policy: policy,
        retry_limit: policy === 'warn' ? 0 : Number(fields.get('retry_limit')),
      }
      let next: AcquisitionTask
      if (isSample) {
        try {
          next = await api.createSampleSession(token, taskName, monitoring, undefined, temporarySample)
        } catch (error) {
          if (!(error instanceof ApiError) || error.code !== 'sample_session_number_exists') throw error
          const { task_id: existingId, replace_filename: filename, replace_manifest_sha256: hash } =
            (error.details ?? {}) as { task_id?: unknown; replace_filename?: unknown; replace_manifest_sha256?: unknown }
          if (typeof existingId !== 'number') throw error
          const replacement = typeof filename === 'string' && filename && typeof hash === 'string' && hash
          hardwareLockStore.completeOperation(operation)
          if (!await confirm({
            title: '摄谱编号已存在',
            message: replacement
              ? `新建批次将替换同名工作文件「${filename}」，原批次记录仍保留在数据库中。是否继续？`
              : '使用该编号创建独立任务？原任务和已保存的谱带会保留。',
            confirmLabel: replacement ? '替换并新建' : '创建独立任务', cancelLabel: '返回',
          })) return
          operation = acquireHardwareOperation({ owner, kind: 'capture_create' }, onToast)
          if (!operation) return
          next = await api.createSampleSession(token, taskName, monitoring, existingId, temporarySample, replacement || undefined)
        }
      } else {
        next = await api.createEvaporationSession(token, preliminary.payload(taskName))
      }
      if (!hardwareLockStore.completeOperation(operation)) return
      if (!isSample) preliminary.reset()
      rememberDraftCheck(next)
      if (isSample) {
        setTemporarySample(false)
        setHistoryPage({ offset: 0, search: '', more: false })
      }
      setTaskName('')
      setTasks((current) => [next, ...current])
      setSelected(next)
      sample.reset()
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
    if (!isSample) {
      try {
        await preliminary.open(screen === 'capture' ? formalTask : null, async () => {
          setBusy(true)
          const fresh = await api.acquisitionOptions(token)
          setOptions(fresh)
          return fresh.preliminary_defaults?.evaporation
        })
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
      {run.alertDialog}
      <PageFileActions target={actionsTarget}>
        {screen === 'capture' ? <>
          {isSample && formalTask?.completed_repeats && onViewSpectra ? <button type="button" className="secondary-button"
            disabled={busy || Boolean(runningTask)} onClick={() => onViewSpectra(`task:${formalTask.id}`)}>查看谱图</button> : null}
          {(canRetest || canRestartRepeats) && !alreadyRetried && <button type="button" className="secondary-button" title="按原条件建立独立草稿，保留原记录，不自动激发"
            disabled={busy || loading || Boolean(runningTask) || retryStop} onClick={retest}>{canRestartRepeats ? '结束并重测' : '同条件重测'}</button>}
          {formalTask?.status === 'completed' && canWrite && (!isSample || nextItem && !pending) &&
            <button type="button" className="secondary-button" disabled={busy || loading || Boolean(runningTask)}
              onClick={() => isSample ? void chooseCaptureSample(existingNext ? `task:${existingNext.id}` : `queue:${nextItem?.id}`) : void openCreate()}>
              {isSample ? '下一样品' : '新一轮摄谱'}</button>}
        </> : <>
          <button type="button" className="secondary-button" onClick={() => void load(historyPage.offset, historyPage.search, historyPage.queue)} disabled={loading || busy}>
            <RefreshCw size={15} className={loading ? 'spin' : ''} />刷新
          </button>
          <button type="button" className="primary-button" disabled={!canWrite || busy || loading || Boolean(runningTask)}
            onClick={openCreate}>新建任务</button>
        </>}
      </PageFileActions>
      <SpectroscopyTaskDialog open={createOpen} title={isSample ? '样品摄谱' : '蒸发曲线摄谱'} busy={busy || loading}
        feedback={createFeedback} onCancel={() => setCreateOpen(false)} actions={<>
          {isSample && !temporarySample && canWriteSamples && onOpenSamples &&
            <button type="button" className="secondary-button" disabled={form.busy}
              onClick={() => sample.openSampleEditor()}>预录样号</button>}
          <button type="submit" form={createFormId} className="primary-button"
            disabled={!canWrite || form.busy || !taskName.trim()}>确定</button>
        </>}>
        {isSample ? createOpen && <SampleAcquisitionForm {...form} temporary={temporarySample} onTemporary={setTemporarySample} formId={createFormId} hideSubmit /> : <EvaporationAcquisitionForm formId={createFormId} create={create} errorField={createFeedback.field} disabled={form.busy || !canWrite}
          name={taskName} onName={setTaskName} {...preliminary.fields} />}
      </SpectroscopyTaskDialog>
      {sample.editor}
      {screen === 'tasks' && <SpectroscopyTaskList key={historyPage.queue?.id ?? 'all'} title={title} busy={busy || loading} runningId={runningTask?.id}
        history={isSample ? { ...historyPage, load, loading, error: history.listError } : undefined}
        tasks={groupedCaptureTasks(tasks.filter(item => item.sample_kind !== 'preheat'))
          .map(item => acquisitionTaskRow(item, tasks, !historyPage.queue, canWrite && canExecute))}
        onView={onViewSpectra ? id => {
          const turn = tasks.find(task => task.id === id)?.capture_turn
          onViewSpectra(!isSample && turn?.multiple && turn.group ? `evaporation:${turn.group}` : `task:${id}`)
        } : undefined}
        onDelete={canWrite ? deleteTask : undefined}
        onChoose={id => void chooseTask(id)} />}
      <main className="sample-acquisition-main spectroscopy-capture-page" data-capture-screen hidden={screen !== 'capture'}>
          <SampleAcquisitionMonitor
            onManageSamples={isSample && canWrite && !runningTask && !loading ? manageSamples : undefined}
            recordTasks={isSample ? sampleRecords : evaporationRecords} recordQueue={inputQueue}
            active={active && screen === 'capture'} sampleMode={isSample} canWriteSamples={canWriteSamples}
            token={token} canExport={canExport} canReadSpectra={canReadSpectra} canReadAnalysis={canReadAnalysis} canReadMethods={canReadMethods} canWrite={canWrite}
            onToast={onToast} finish={() => setScreen('tasks')}
            formalTask={formalTask} hasQueuedSample={Boolean(pending || nextUnnamed || canRepeatStopped || canContinueEvaporation)}
            sampleReady={sample.sampleReady}
            onChooseTurnTask={id => void chooseEvaporationTurn(id)} onShowFormalTask={() => { if (formalTask) void chooseCaptureSample(`task:${formalTask.id}`) }}
            sampleInput={isSample ? sample.input : <label><span>蒸发谱带名:</span>
              {band.input('蒸发谱带名', busy || loading, canExecute && !runningTask, formalTask?.sample_name ?? '')}
            </label>}
            canFinish={!busy && !loading && !runningTask}
            inputToolbar={isSample && sample.toolbar}
            selected={selected}
            apply={apply}
            intervene={decision => apply(decision.action === 'stop' ? 'stop' : 'resume', undefined, false, decision)}
            busy={busy}
            canExecute={canExecute && (!runningTask || selected?.id === runningTask.id)}
            canStart={Boolean(canContinueEvaporation || canRepeatStopped || nextUnnamed || pending && !runningTask || !preview && !inputCleared && formalTask && formalTask.sample_kind !== 'preheat' &&
              (formalTask.status === 'paused' && formalTask.turns?.awaiting_turn || !runningTask && ['draft', 'between_repeats'].includes(formalTask.status)))}
            canPreheat={canWrite && Boolean(selected && ['draft', 'between_repeats', 'completed', 'failed', 'stopped'].includes(selected.status))}
            ccdIndex={ccdIndex}
            setCcdIndex={setCcdIndex}
            selectedCcd={selectedCcd}
            selectedPoints={selectedPoints}
          />
        </main>

    </div>
  )
}
