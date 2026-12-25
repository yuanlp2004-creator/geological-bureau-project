import type { AcquisitionSample, AcquisitionTask } from '../../api/acquisition'
import type { SampleQueue } from '../../api/sampleQueues'

export function sampleSessionId(task: AcquisitionTask) {
  const id = task.excitation_condition.sample_session_id
  return typeof id === 'string' && /^[a-f0-9]{32}$/.test(id) ? id : undefined
}

export function sampleRecordTasks(tasks: readonly AcquisitionTask[], task?: AcquisitionTask | null) {
  if (!task || task.task_kind !== 'sample' || task.sample_kind === 'preheat' || task.discarded_at) return []
  const session = sampleSessionId(task)
  const members = tasks.filter(item => item.task_kind === 'sample' && !item.discarded_at && item.sample_kind !== 'preheat'
    && item.method_version_id === task.method_version_id && item.device_profile_id === task.device_profile_id
    && item.ccd_layout_id === task.ccd_layout_id && sampleSessionId(item) === session)
  if (session) return members

  // Older tasks have no stable session identity. Only combine unambiguous members of
  // the same numbered queue run. A repeated queue item could be a second run.
  if (!task.queue_id || !task.queue_item_id || !task.method_version_id) return [task]
  const conditions = JSON.stringify(task.excitation_condition)
  const older = members.filter(item => item.name === task.name && item.queue_id === task.queue_id
    && item.queue_item_id && item.storage_mode === task.storage_mode && item.burn_frame_count === task.burn_frame_count
    && item.dark_frame_count === task.dark_frame_count && JSON.stringify(item.excitation_condition) === conditions)
  const seen = new Set([task.queue_item_id])
  for (const item of older) {
    if (item.id === task.id || !item.queue_item_id) continue
    if (seen.has(item.queue_item_id)) return [task]
    seen.add(item.queue_item_id)
  }
  return older
}

export function captureRecords(formal: AcquisitionTask | null | undefined, tasks: readonly AcquisitionTask[]) {
  const sources = new Map<number, AcquisitionTask>()
  if (formal) {
    for (const task of [...tasks, formal]) {
      if (task.task_kind === formal.task_kind && task.sample_kind !== 'preheat' && !task.discarded_at)
        sources.set(task.id, task)
    }
  }
  const completed = Array.from(sources.values()).flatMap(task => task.samples.filter(sample =>
    sample.task_id === task.id && sample.sample_kind !== 'preheat' && sample.bands.length > 0
    && sample.finalized && !sample.discarded && !sample.sample_hidden && sample.status === 'completed'))
    .sort((a, b) => {
      if (formal?.task_kind !== 'sample') return a.id - b.id
      if (typeof a.sample_order === 'number' && typeof b.sample_order === 'number') return a.sample_order - b.sample_order
      return Date.parse(a.completed_at ?? a.created_at) - Date.parse(b.completed_at ?? b.created_at) || a.id - b.id
    })
  return { sources, completed }
}

// A repeat is another record of the same specimen. Empty queue slots do not count.
// This fallback also covers operators who cannot read spectrum numbering overrides.
export function captureSequences(samples: readonly AcquisitionSample[], queue?: SampleQueue) {
  const sequence = new Map<string, number>()
  const positions = new Map<number, number>()
  if (queue) {
    for (const row of queue.items) {
      if (row.repeats > 0 && (row.post_name || row.pre_name)) sequence.set(`row:${row.id}`, sequence.size + 1)
    }
  }
  for (const sample of samples) {
    const key = sample.queue_item_id == null ? `task:${sample.task_id}` : `row:${sample.queue_item_id}`
    if (!sample.sample_name) {
      positions.set(sample.id, sample.queue_item_id == null ? -1 : 0)
      continue
    }
    if (!sequence.has(key)) sequence.set(key, sequence.size + 1)
    positions.set(sample.id, sequence.get(key)!)
  }
  return positions
}
