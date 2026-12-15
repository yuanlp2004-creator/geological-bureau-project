import type { AcquisitionTask, DispersionTask } from '../../api'

export type CaptureTask = AcquisitionTask | DispersionTask
export type CaptureAction = 'start' | 'preheat' | 'pause' | 'resume' | 'stop'
export type CaptureDraft<T> = { draft: T; first?: T; mismatch?: string }

export function isAcquisitionTask(task: CaptureTask): task is AcquisitionTask {
  return 'task_kind' in task
}

const collecting = new Set(['countdown', 'pre_excitation', 'burn', 'dark'])

export function captureClock(task: CaptureTask | null, automaticId: number | null, dispersion: boolean) {
  if (!task) return null
  const running = collecting.has(task.status)
  // Server-owned sequences (including simulator multi-turn runs) never accept a client step.
  if (task.active_capture_id != null || running && task.profile.transport === 'serial') {
    return { remote: true, delay: 250 }
  }
  if (!running || automaticId !== task.id) return null
  const period = task.status === 'pre_excitation' && task.pre_excitation_seconds > 0
    ? task.pre_excitation_seconds : task.sampling_period_seconds
  return { remote: false, delay: dispersion ? 850 : Math.max(250, 1000 * period) }
}

export async function readActiveTurn<T extends CaptureTask>(id: number, read: (id: number) => Promise<T>) {
  const task = await read(id)
  return task.active_capture_id != null && task.active_capture_id !== task.id ? read(task.active_capture_id) : task
}

const interrupted = (status: string) => status === 'stopped' || status === 'failed'
export const interruptedTurn = (task: CaptureTask) => task.capture_turns?.find(turn => interrupted(turn.status))

export function captureInterrupted(task: CaptureTask) {
  return interrupted(task.status) || Boolean(interruptedTurn(task))
}

// Multiple exposures can have identical names, while one exposure can span many turns.
export function bandSeries(task?: CaptureTask | null) {
  const turn = task?.capture_turn
  return typeof turn?.band_series === 'string' ? turn.band_series : turn?.group
}

export function completedBand(task?: CaptureTask | null) {
  return Boolean(task?.capture_turn?.group && task.status === 'completed' && task.active_capture_id == null
    && task.capture_turns?.length && task.capture_turns.every(turn => turn.status === 'completed'))
}

export function sameCaptureSetup(task: CaptureTask, draft: CaptureTask) {
  if (isAcquisitionTask(task)) {
    if (!isAcquisitionTask(draft) || draft.task_kind !== task.task_kind || draft.sample_kind === 'preheat'
      || draft.method_version_id !== task.method_version_id) return false
  } else if (isAcquisitionTask(draft) || draft.condition.preheat) return false
  return draft.status === 'draft' && draft.active_capture_id == null && draft.device_profile_id === task.device_profile_id
    && draft.profile.transport === task.profile.transport && draft.ccd_layout_id === task.ccd_layout_id
    && draft.method_id === task.method_id && draft.method_version === task.method_version
}

// Retests may start a fresh series. A continuation must keep both the series and the requested name.
export async function prepareBandDraft<T extends CaptureTask>(source: T, first: T, singleTurn: boolean,
  read: (id: number) => Promise<T>, name: string | undefined, label: string): Promise<CaptureDraft<T>> {
  let draft = first
  if (singleTurn && source.capture_turn?.multiple) {
    const turn = first.capture_turns?.find(item => item.turn_index === source.capture_turn?.turn_index)
    if (!turn) throw new Error('无法确定所选转角，请重新核对摄谱任务')
    if (turn.id !== first.id) draft = await read(turn.id)
    if (draft.id !== turn.id || draft.capture_turn?.turn_index !== turn.turn_index ||
        draft.capture_turn?.group !== first.capture_turn?.group || draft.capture_turn?.angle_deg !== source.capture_turn.angle_deg)
      throw new Error('转角摄谱任务已变化，请重新核对转角')
  }
  const actualName = isAcquisitionTask(draft) ? draft.sample_name : draft.condition.band_name
  const valid = sameCaptureSetup(source, draft) && (name === undefined || bandSeries(draft) === bandSeries(source) && actualName === name)
  return { first, draft, mismatch: valid ? undefined : label + '条件已变化，未启动摄谱，请核对当前任务' }
}
