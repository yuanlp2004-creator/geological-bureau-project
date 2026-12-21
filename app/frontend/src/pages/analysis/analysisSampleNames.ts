import type { AnalysisRun } from '../../api'
import { sampleNumberLabel } from '../../components/sampleNumberLabel'

export function analysisSampleLabel(run: AnalysisRun | null | undefined, position: number) {
  const sample = run?.samples[position]
  const fixed = run?.input_snapshot?.samples?.[position]
  return sampleNumberLabel(sample?.sample_name, typeof fixed === 'object' ? fixed : undefined)
}

// 只按本批的组位置或任务归并，避免同名样品串组，也不读取采集端后来修改的标签。
export function groupSampleLabel(run: AnalysisRun) {
  const groups = new Map<string, Set<string>>()
  for (const [index, fixed] of (run.input_snapshot?.samples ?? []).entries()) {
    if (typeof fixed !== 'object' || fixed.sample_name_original == null) continue
    const key = fixed.sample_group_position != null ? `g${fixed.sample_group_position}` : `t${fixed.acquisition_task_id}`
    const names = groups.get(key) ?? new Set<string>()
    names.add(analysisSampleLabel(run, index))
    groups.set(key, names)
  }
  return (sample: { sample_name: string; sample_group_position?: number | null; acquisition_task_id?: number }) => {
    const key = sample.sample_group_position != null ? `g${sample.sample_group_position}` : `t${sample.acquisition_task_id}`
    const names = groups.get(key)
    return names?.size ? [...names].join('、') : sample.sample_name
  }
}
