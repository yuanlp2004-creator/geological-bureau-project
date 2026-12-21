import { useEffect, useLayoutEffect, useRef, useState, type Dispatch, type RefObject, type SetStateAction } from 'react'
import { acquireHardwareOperation, hardwareLockStore, useHardwareOwner } from '../../stores/hardwareLockStore'
import type { CaptureRecovery, OperationToken } from '../../stores/hardwareLockStoreCore'
import { updateCaptureTask } from './CaptureTurnPages'
import { useCaptureAlerts } from './useCaptureAlerts'
import { captureActivity, checkCaptureShutdown, ensureCaptureConnection } from './captureConnection'
import { captureClock, isAcquisitionTask, readActiveTurn, type CaptureAction, type CaptureDraft, type CaptureTask } from './captureWorkflow'

type RunOptions<T extends CaptureTask> = {
  token: string
  active: boolean
  canExecute: boolean
  canWrite: boolean
  recovery: CaptureRecovery
  generation: RefObject<number>
  selected: T | null
  runningTask?: T
  setSelected: (task: T) => void
  setTasks: Dispatch<SetStateAction<T[]>>
  busy: boolean
  setBusy: (value: boolean) => void
  onToast: (message: string) => void
  read: (id: number) => Promise<T>
  step: (id: number) => Promise<T>
  recover?: (id: number, generation: number, action: CaptureAction | 'step', error: unknown) => Promise<void>
}

type Control<T> = {
  action: CaptureAction
  target: T
  execute: (task: T) => Promise<T>
  prepare?: () => Promise<CaptureDraft<T>>
  onPrepared?: () => void
  onDraftSelected?: () => void
  message?: (task: T) => string
}

type PendingControl<T> = { operation: OperationToken; execution?: Promise<T> }

type Choice<T> = {
  id: number
  profileId?: number
  read: () => Promise<T>
  check?: (task: T) => boolean
  checked?: (task: T) => void
  accept: (task: T) => void
  onFailure?: () => void
}

// One owner and one pending frame per mounted workbench. A new command invalidates the
// pending frame's UI result, but pause/stop still wait for it to leave the instrument.
export function useCaptureRun<T extends CaptureTask>(options: RunOptions<T>) {
  const { token, active, canExecute, canWrite, selected, runningTask, recovery, busy, setBusy, onToast, setTasks, setSelected } = options
  const { owner } = recovery
  const dispersion = owner === 'dispersion'
  const alerts = useCaptureAlerts(active, owner, selected)
  useHardwareOwner(token, owner, active, recovery)
  const { generation } = options
  const pendingStep = useRef<Promise<void> | null>(null)
  const controlling = useRef<PendingControl<T> | null>(null)
  const [automaticId, setAutomaticId] = useState<number | null>(null)
  useLayoutEffect(() => {
    setAutomaticId(current => canExecute && current === selected?.id ? current : null)
  }, [selected?.id, canExecute])
  // A dispersion list load can select a fallback row while opening an imported WDT.
  // Its explicit choose() already invalidates earlier requests. Sample selection can
  // also be changed directly by a local queue edit and needs an ID guard.
  const selectionKey = dispersion ? null : selected?.id
  useLayoutEffect(() => () => { generation.current++ }, [generation, selectionKey, token])
  useLayoutEffect(() => { setAutomaticId(null) }, [token])

  function applyTask(task: T, message?: string) {
    setSelected(task)
    setTasks(current => updateCaptureTask(current, task))
    if (message) onToast(message)
  }

  const clock = captureClock(selected, automaticId, dispersion)
  const delay = clock?.delay
  const remote = clock?.remote
  const poll = async (live: () => boolean) => {
    if (!selected || !clock || busy || controlling.current || pendingStep.current) return
    if (!clock.remote && hardwareLockStore.getSnapshot().status !== 'capturing') return
    const epoch = generation.current
    const valid = () => live() && epoch === generation.current
    const observation = hardwareLockStore.observation(token)
    try {
      const next = clock.remote ? await readActiveTurn(selected.id, options.read) : await options.step(selected.id)
      if (!valid()) return
      hardwareLockStore.observeCapture(observation, owner, captureActivity(next), selected.active_capture_id ?? selected.id)
      applyTask(next)
      alerts.outcome(next)
      if (!captureClock(next, automaticId, dispersion)) setAutomaticId(null)
    } catch (error) {
      if (!valid()) return
      setAutomaticId(null)
      hardwareLockStore.observeFailure(token, observation, error, recovery)
      alerts.failure(error, 'step', dispersion ? '色散操作失败' : '摄谱推进失败')
      await options.recover?.(selected.id, epoch, 'step', error)
    }
  }
  // Drawing a new frame must not restart the sample/evaporation clock. Dispersion
  // deliberately waits its full interval after the preceding request completes.
  const latestPoll = useRef(poll)
  useLayoutEffect(() => { latestPoll.current = poll })
  useEffect(() => {
    if (!active || !dispersion && !canExecute || delay == null) return
    let live = true
    let timer: number
    const tick = () => {
      if (!live) return
      if (!pendingStep.current && !controlling.current) {
        const request = latestPoll.current(() => live).finally(() => {
          if (pendingStep.current === request) pendingStep.current = null
          if (live && dispersion) timer = window.setTimeout(tick, delay)
        })
        pendingStep.current = request
      } else if (dispersion) timer = window.setTimeout(tick, delay)
    }
    timer = dispersion ? window.setTimeout(tick, delay) : window.setInterval(tick, delay)
    return () => {
      live = false
      window.clearTimeout(timer)
    }
  }, [active, canExecute, delay, dispersion, remote, selected?.id, selected?.active_capture_id, selected?.status, token])

  const occupied = () => Boolean(controlling.current || pendingStep.current)
  async function choose(choice: Choice<T>) {
    if (occupied()) return
    const operation = acquireHardwareOperation({ owner, kind: 'capture_choose', taskId: choice.id, profileId: choice.profileId }, onToast)
    if (!operation) return
    alerts.reset()
    const epoch = ++generation.current
    controlling.current = { operation }
    setAutomaticId(null)
    setBusy(true)
    try {
      const task = await choice.read()
      if (epoch === generation.current && hardwareLockStore.owns(operation) && canExecute && !task.position_controlled && choice.check?.(task)) {
        await ensureCaptureConnection(token, task.device_profile_id, task.profile.transport, dispersion ? 'dispersion' : 'acquisition', operation)
        if (epoch === generation.current && hardwareLockStore.owns(operation)) choice.checked?.(task)
      }
      if (!hardwareLockStore.completeOperation(operation, { capture: captureActivity(task) ?? undefined })) return
      if (epoch === generation.current) choice.accept(task)
    } catch (error) {
      hardwareLockStore.failOperation(operation, error, recovery)
      if (epoch === generation.current) {
        choice.onFailure?.()
        if (!alerts.failure(error, 'choose', '读取摄谱任务失败'))
          onToast(error instanceof Error ? error.message : '读取摄谱任务失败')
      }
    } finally {
      controlling.current = null
      setBusy(false)
    }
  }

  async function control(command: Control<T>) {
    const { action, prepare } = command
    let target = command.target
    const halt = action === 'pause' || action === 'stop'
    const starting = action === 'start' || action === 'preheat'
    if (!active || !selected) return
    if (!canExecute) return onToast('当前账户没有采集执行权限')
    if ((action === 'preheat' || prepare) && !canWrite) return onToast('当前账户没有采集写入权限')
    if (starting && runningTask && !(action === 'start' && isAcquisitionTask(selected) && selected.turns?.awaiting_turn))
      return onToast('当前摄谱尚未结束，请先完成或停止摄谱')
    const previous = controlling.current
    const taskId = target.active_capture_id ?? target.id
    const interrupt = action === 'stop' && previous && previous.operation.owner === owner
      && previous.operation.kind !== 'capture_choose' && previous.operation.taskId === taskId
      && (runningTask?.active_capture_id ?? taskId) === taskId && hardwareLockStore.owns(previous.operation)
    if (interrupt && previous.operation.kind === 'capture_stop') return
    if (!interrupt && (previous || busy || pendingStep.current && !halt))
      return onToast('当前采集控制操作尚未完成，请稍后再试')
    const handoff = starting && hardwareLockStore.getSnapshot().status === 'connected_idle' && target.profile.transport === 'serial'
    let operation: OperationToken | null = acquireHardwareOperation(prepare
      ? { owner, kind: 'capture_create', profileId: target.device_profile_id }
      : { owner, kind: `capture_${action}`, profileId: target.device_profile_id,
          taskId: runningTask?.active_capture_id ?? taskId }, onToast)
    if (!operation) return
    const epoch = ++generation.current
    const pending: PendingControl<T> = { operation }
    alerts.reset()
    controlling.current = pending
    if (halt) setAutomaticId(null)
    setBusy(true)
    try {
      // Reserve stop before awaiting an in-flight command. Its late success or
      // failure must not restart polling, release the stop lock or cancel stop.
      if (previous?.execution) await previous.execution.catch(() => undefined)
      else if (pendingStep.current) await pendingStep.current
      if (epoch !== generation.current || !hardwareLockStore.owns(operation)) {
        hardwareLockStore.completeOperation(operation)
        return
      }
      if (prepare) {
        const { draft, first, mismatch } = await prepare()
        if (!hardwareLockStore.completeOperation(operation) || epoch !== generation.current) return
        if (first) setTasks(current => updateCaptureTask(updateCaptureTask(current, first), draft))
        if (!mismatch) command.onPrepared?.()
        target = draft
        operation = mismatch ? null : acquireHardwareOperation({
          owner, kind: 'capture_start', profileId: draft.device_profile_id, taskId: draft.id
        }, onToast)
        // A valid draft and a fresh lock are both required before any exposure.
        if (!operation) {
          command.onDraftSelected?.()
          applyTask(draft, mismatch)
          return
        }
        pending.operation = operation
      }
      pending.execution = command.execute(target)
      const next = await pending.execution
      if (halt) checkCaptureShutdown(next)
      if (!hardwareLockStore.completeOperation(operation, { capture: captureActivity(next), portReleased: handoff })) return
      if (epoch !== generation.current) return
      if (prepare) command.onDraftSelected?.()
      applyTask(next, command.message?.(next))
      if (!halt || next.stop_confirmed !== true) alerts.outcome(next)
      setAutomaticId(!halt && captureClock(next, next.id, dispersion) ? next.id : null)
    } catch (error) {
      if (operation) hardwareLockStore.failOperation(operation, error, recovery)
      if (epoch !== generation.current) return
      setAutomaticId(null)
      const fallback = halt ? '停止操作失败，请重试' : '采集控制失败'
      if (!alerts.failure(error, halt ? 'stop' : 'control', fallback))
        onToast(error instanceof Error ? error.message : fallback)
      await options.recover?.(target.id, epoch, action, error)
    } finally {
      if (controlling.current === pending) {
        controlling.current = null
        setBusy(false)
      }
    }
  }

  return { control, choose, occupied, applyTask, alertDialog: alerts.dialog }
}
