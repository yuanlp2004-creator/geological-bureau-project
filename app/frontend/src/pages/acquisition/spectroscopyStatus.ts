export type SpectroscopyStatusTone = 'neutral' | 'ready' | 'running' | 'burn' | 'warning' | 'danger' | 'success'

const statuses = {
  idle: { label: '空闲', tone: 'neutral' },
  ready_to_capture: { label: '待测', tone: 'ready' },
  queue_pending: { label: '未完成', tone: 'warning' },
  positioned: { label: '转角已定位', tone: 'ready' },
  positioning: { label: '正在定位转角', tone: 'running' },
  countdown: { label: '倒计时', tone: 'running' },
  pre_excitation: { label: '预激发', tone: 'running' },
  burn: { label: '激发燃弧', tone: 'burn' },
  dark: { label: '暗电流', tone: 'running' },
  between_repeats: { label: '轮次之间', tone: 'warning' },
  awaiting_turn: { label: '等待人工切角', tone: 'warning' },
  paused: { label: '已暂停', tone: 'warning' },
  stopping: { label: '停止中', tone: 'warning' },
  continuing: { label: '连续摄谱中', tone: 'running' },
  failed: { label: '失败', tone: 'danger' },
  completed: { label: '已完成', tone: 'success' },
  stopped: { label: '已停止', tone: 'neutral' }
} satisfies Record<string, { label: string; tone: SpectroscopyStatusTone }>

export type SpectroscopyStatusKey = keyof typeof statuses

type TimingTask = {
  id: number
  adapter_session_id: string | null
  current_repeat_index?: number
  turns?: { turn_index: number }
  burn_frames_captured: number
  dark_frames_captured: number
  dark_frame_count: number
} & (
  | { burn_frame_count: number; burn_cycle_seconds: number; dark_cycle_seconds: number }
  | { frame_count: number; sampling_period_seconds: number }
)

// Only the current phase has a known schedule. A manual repeat, motor move or
// transfer delay must never run down an estimate for a later phase.
export function capturePhaseTiming(task: TimingTask, phase: string) {
  if (phase !== 'burn' && phase !== 'dark') return null
  const burn = phase === 'burn'
  const count = burn ? ('burn_frame_count' in task ? task.burn_frame_count : task.frame_count) : task.dark_frame_count
  const captured = burn ? task.burn_frames_captured : task.dark_frames_captured
  const cycle = 'burn_cycle_seconds' in task
    ? burn ? task.burn_cycle_seconds : task.dark_cycle_seconds
    : task.sampling_period_seconds
  const remaining = (count - captured) * cycle
  if (!(remaining > 0) || !Number.isFinite(remaining)) return null
  const key = [task.id, task.adapter_session_id, task.current_repeat_index, task.turns?.turn_index, phase, captured, cycle].join(':')
  return { key, cycle, remaining }
}

export function remainingPhaseLabel({ remaining, cycle }: NonNullable<ReturnType<typeof capturePhaseTiming>>, elapsed: number) {
  if (elapsed >= cycle) return '等待收帧'
  // Frame periods such as 0.14 s can multiply to 7.000000000000001 s.
  const milliseconds = Math.round((remaining - elapsed) * 1000)
  return `剩余约 ${Math.max(1, Math.ceil(milliseconds / 1000))} 秒`
}

export type SpectroscopyStatus = { key: SpectroscopyStatusKey; label: string; tone: SpectroscopyStatusTone; detail?: string }
export type SpectroscopyStatusInput = {
  status?: string
  awaitingTurn?: boolean
  positioned?: boolean
  positioning?: boolean
  failureReason?: string | null
}

export function resolveSpectroscopyStatus({ status, awaitingTurn, positioned, positioning, failureReason }: SpectroscopyStatusInput): SpectroscopyStatus {
  let key: SpectroscopyStatusKey
  if (status === 'failed' || status === 'stopping' || status === 'completed' || status === 'stopped') key = status
  else if (status === 'paused') key = awaitingTurn ? 'awaiting_turn' : 'paused'
  else if (positioning) key = 'positioning'
  else if (status === 'draft' || status === 'ready' || !status) key = positioned ? 'positioned' : 'idle'
  else key = Object.prototype.hasOwnProperty.call(statuses, status) ? status as SpectroscopyStatusKey : 'idle'

  const detail = key === 'failed' ? failureReason || undefined
    : key === 'between_repeats' ? '等待人工点击试样摄谱以开始下一次重复' : undefined
  return { key, ...statuses[key], detail }
}

type CaptureTaskStatus = {
  id?: number
  active_capture_id?: number
  status: string
  positioned?: boolean
  positioning?: boolean
  turns?: { positioned?: boolean; awaiting_turn?: boolean }
  last_event?: { details?: Record<string, unknown> } | null
  last_message?: string
  failure_message?: string | null
  failure_code?: string | null
}

export function captureStatusInput(task?: CaptureTaskStatus | null): SpectroscopyStatusInput {
  return {
    // A saved turn can still belong to an active sequence, including its cleanup.
    status: task?.status === 'completed' && task.active_capture_id != null ? 'continuing' : task?.status,
    awaitingTurn: task?.turns?.awaiting_turn,
    positioned: task?.turns?.positioned ?? task?.positioned ?? Boolean(task?.last_event?.details?.turn_position),
    positioning: task?.positioning ?? (task?.last_message === '正在定位转角'),
    failureReason: task?.failure_message || task?.failure_code
  }
}

const turnStatusPriority: readonly SpectroscopyStatusKey[] = [
  'stopping', 'positioning', 'countdown', 'pre_excitation', 'burn', 'dark', 'between_repeats',
  'failed', 'awaiting_turn', 'paused', 'stopped', 'positioned'
]

export function captureTaskPresentation(
  task: CaptureTaskStatus & { capture_turns?: { id?: number; status: string; angle_deg: number }[] },
  details: string,
  relatedTasks: readonly CaptureTaskStatus[] = [],
) {
  const { status, capture_turns: turns } = task
  if (!turns?.length) return { status, badge: resolveSpectroscopyStatus(captureStatusInput(task)), details }

  const turnStatuses = turns.map(turn => {
    const member = turn.id === undefined || turn.id === task.id ? task : relatedTasks.find(item => item.id === turn.id)
    return resolveSpectroscopyStatus({ ...captureStatusInput(member), status: turn.status })
  })
  const completedCount = turnStatuses.filter(turn => turn.key === 'completed').length
  let priority: SpectroscopyStatus | undefined
  for (const key of turnStatusPriority) {
    priority = turnStatuses.find(turn => turn.key === key)
    if (priority) break
  }
  const badge = priority ?? (completedCount > 0 && completedCount < turns.length
    ? { key: 'idle', label: '待续采', tone: 'neutral' } as const
    : resolveSpectroscopyStatus(captureStatusInput({ status: completedCount === turns.length ? 'completed' : 'draft',
      active_capture_id: task.active_capture_id })))
  return { status, badge, details: `${turns.map(turn => `${turn.angle_deg}°`).join(' / ')} · ${completedCount}/${turns.length} 转角完成` }
}
