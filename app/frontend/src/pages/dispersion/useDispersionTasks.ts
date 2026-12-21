import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { api, type DispersionOptions, type DispersionTask, type MethodRecord } from '../../api'
import { acquireHardwareOperation, hardwareLockStore, useHardwareStopRetry } from '../../stores/hardwareLockStore'
import { activeCaptureTask, captureActivity, useRunningCapture } from '../acquisition/captureConnection'
import { useCaptureRun } from '../acquisition/useCaptureRun'
import { usePreliminaryConditions } from '../acquisition/usePreliminaryConditions'
import { bandSeries, captureInterrupted, completedBand } from '../acquisition/captureWorkflow'
import { useCompletedBandTurns } from '../acquisition/PreliminaryBand'
import type { Props } from './dispersionView'

const owner = 'dispersion'
const pageSize = 200

async function readTasks(token: string, untilRunning = false) {
  const tasks: DispersionTask[] = []
  for (let offset = 0; ; offset += pageSize) {
    const page = await api.dispersionTasks(token, pageSize, offset)
    tasks.push(...page)
    if (page.length < pageSize || untilRunning && activeCaptureTask(page)) return tasks
  }
}

export function useDispersionTasks({ token, canWrite, canExecute, canReadMethods, onToast, view, visible }: Props & {
  canReadMethods: boolean
  view: 'capture' | 'curve'
  visible: boolean
}) {
  const recovery = useMemo(() => ({ owner, read: async () =>
    captureActivity(activeCaptureTask(await readTasks(token, true))) }), [token])
  const [options, setOptions] = useState<DispersionOptions | null>(null)
  const [tasks, setTasks] = useState<DispersionTask[]>([])
  const [methods, setMethods] = useState<MethodRecord[]>([])
  const [capture, setActive] = useState<DispersionTask | null>(null)
  const [review, setReview] = useState<{ source: number; id: number }>()
  const active = view === 'capture' && review && capture?.id === review.source && completedBand(capture)
    ? tasks.find(item => item.id === review.id && bandSeries(item) === bandSeries(capture)) ?? capture : capture
  const [screen, setScreen] = useState<'tasks' | 'capture'>('tasks')
  const [createOpen, setCreateOpen] = useState(false)
  const [readFailed, setReadFailed] = useState(false)
  const [selectedCcd, setSelectedCcd] = useState(0)
  const [bindMethodId, setBindMethodId] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const runningTask = useRunningCapture(owner, tasks)
  useEffect(() => {
    if (view !== 'capture' || !runningTask) return
    setActive(current => current?.id === runningTask.id ? current : runningTask)
    setScreen('capture')
    setCreateOpen(false)
  }, [runningTask, view, active?.id])

  const generation = useRef(0)
  const mounted = useRef(false)
  const editing = useRef(false)
  const ticket = useCallback(() => {
    const epoch = generation.current
    return () => mounted.current && generation.current === epoch
  }, [])
  useLayoutEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [token])

  const run = useCaptureRun<DispersionTask>({
    token, recovery, generation, active: visible && view === 'capture', canExecute, canWrite,
    selected: capture, setSelected: setActive, runningTask, setTasks, busy, setBusy, onToast,
    read: id => api.dispersionTask(token, id), step: id => api.stepDispersionTask(token, id),
    async recover(id, epoch, action) {
      // A failed start may have been recorded. Never replay the command or test the port.
      if (action !== 'start') return
      const fresh = await api.dispersionTask(token, id).catch(() => undefined)
      if (generation.current === epoch && fresh) run.applyTask(fresh)
    }
  })
  const preliminary = usePreliminaryConditions()
  const { initialize } = preliminary
  const choose = async (id: number, checkConnection = true) => {
    if (editing.current) return
    const known = tasks.find(task => task.id === id)
    const check = canExecute && checkConnection && view === 'capture'
    await run.choose({
      id, profileId: check && known?.status === 'draft' && !known.position_controlled ? known.device_profile_id : undefined,
      read: () => api.dispersionTask(token, id),
      check: task => check && ['draft', 'ready'].includes(task.status),
      accept(task) {
        setSelectedCcd(current => task.ccd_indices.includes(current) ? current : task.ccd_indices[0] ?? 0)
        setReadFailed(false)
        run.applyTask(task)
        if (view === 'capture') setScreen('capture')
      },
      onFailure: () => { if (view === 'curve') setReadFailed(true) }
    })
  }

  const loadRequest = useRef(0)
  const load = useCallback(async () => {
    const observation = hardwareLockStore.observation(token)
    const current = ticket(),
      requestId = ++loadRequest.current
    const valid = () => current() && requestId === loadRequest.current
    setBusy(true)
    try {
      const [nextOptions, nextTasks, nextMethods] = await Promise.all([
        api.dispersionOptions(token),
        readTasks(token),
        view === 'curve' && canReadMethods ? api.methods(token) : Promise.resolve([])
      ])
      if (!valid()) return
      hardwareLockStore.observeCapture(observation, owner, captureActivity(activeCaptureTask(nextTasks)))
      initialize(nextOptions.preliminary_defaults)
      setReadFailed(false)
      setOptions(nextOptions)
      const visibleTasks = view === 'curve' ? nextTasks.filter((task) => !task.condition.preheat) : nextTasks
      setTasks(visibleTasks)
      setActive((current) =>
        current ? (visibleTasks.find((item) => item.id === current.id) ?? visibleTasks[0] ?? null) : (visibleTasks[0] ?? null)
      )
      setMethods(nextMethods.filter((item) => item.current_version !== null && item.status !== 'deleted'))
      setBindMethodId((current) => current ?? nextMethods.find((item) => item.current_version !== null)?.id ?? null)
    } catch (error) {
      if (valid()) {
        setReadFailed(true)
        onToast(error instanceof Error ? error.message : '无法读取色散任务')
      }
    } finally {
      if (valid()) setBusy(false)
    }
  }, [canReadMethods, onToast, token, view, initialize, ticket])

  const deleteTask = async (id: number) => {
    const task = tasks.find(item => item.id === id)
    if (!task || !canWrite || busy || editing.current || run.occupied() || runningTask) throw new Error('当前色散任务无法删除')
    setBusy(true)
    try {
      await api.deleteDispersionTask(token, id)
      const removed = new Set([id, ...(task.capture_turns?.map(turn => turn.id) ?? [])])
      setTasks(current => current.filter(item => !removed.has(item.id)))
      setActive(current => current && removed.has(current.id) ? null : current)
      onToast('色散摄谱任务已删除')
      await load()
    } finally {
      setBusy(false)
    }
  }

  useEffect(() => {
    void load()
  }, [load])
  useEffect(() => {
    if (!active || !active.ccd_indices.includes(selectedCcd)) setSelectedCcd(active?.ccd_indices[0] ?? 0)
  }, [active, selectedCcd])

  const formalTask = capture?.condition.preheat
    ? tasks.find((task) => task.id === capture.condition.preheat_source_task_id) : capture
  const retryStop = useHardwareStopRetry(owner, capture?.active_capture_id ?? capture?.id)
  const series = bandSeries(formalTask)
  const canContinue = canWrite && canExecute && !runningTask && !retryStop && completedBand(formalTask)
    && !formalTask?.condition.source_record_id && !formalTask?.condition.source_sha256
  useCompletedBandTurns(token, screen === 'capture' && view === 'capture' ? formalTask : null, api.dispersionTask, setTasks, onToast)
  const canRetest = Boolean(canWrite && active && !active.condition.preheat && !active.condition.source_record_id
    && !active.condition.source_sha256 && captureInterrupted(active))

  async function create(work: () => Promise<DispersionTask>, message: string, reportError?: (error: unknown) => void) {
    if (!canWrite || busy || runningTask || editing.current || run.occupied()) return
    const hardware = acquireHardwareOperation({ owner, kind: 'capture_create' }, onToast)
    if (!hardware) return
    const valid = ticket()
    setBusy(true)
    try {
      const task = await work()
      if (!hardwareLockStore.completeOperation(hardware) || !valid()) return
      run.applyTask(task, message)
      return task
    } catch (error) {
      hardwareLockStore.failOperation(hardware, error, recovery)
      if (valid()) {
        if (reportError) reportError(error)
        else onToast(error instanceof Error ? error.message : '创建色散摄谱失败')
      }
    } finally {
      if (valid()) setBusy(false)
    }
  }
  const retest = () => {
    if (active && canRetest && !retryStop)
      return create(() => api.retestDispersionTask(token, active.id), '已创建独立重测任务，请核对后点击试样摄谱')
  }

  // Only the curve view edits lines or calibration versions. It never starts an instrument operation.
  const change = (work: (id: number) => Promise<unknown>, message = '', reportError?: (error: unknown) => void) => {
    if (view !== 'curve' || !active || !canWrite || busy || runningTask || active.condition.preheat || editing.current) return
    const valid = ticket()
    const observation = hardwareLockStore.observation(token)
    editing.current = true
    setBusy(true)
    return (async () => {
      try {
        await work(active.id)
        const task = await api.dispersionTask(token, active.id)
        if (!valid()) return
        hardwareLockStore.observeCapture(observation, owner, captureActivity(task), active.active_capture_id ?? active.id)
        run.applyTask(task, message)
        return task
      } catch (error) {
        if (!valid()) return
        hardwareLockStore.observeFailure(token, observation, error, recovery)
        if (reportError) reportError(error)
        else onToast(error instanceof Error ? error.message : '色散操作失败')
      } finally {
        editing.current = false
        if (valid()) setBusy(false)
      }
    })()
  }

  return {
    active, capture, setReview, screen, setScreen, createOpen, setCreateOpen, readFailed, selectedCcd, setSelectedCcd,
    bindMethodId, setBindMethodId, options, setOptions, tasks, methods, busy, setBusy, runningTask, ticket, load,
    choose, create, deleteTask, change, control: run.control, alertDialog: run.alertDialog, formalTask, retryStop, series, canContinue, canRetest,
    retest, preliminary
  }
}
