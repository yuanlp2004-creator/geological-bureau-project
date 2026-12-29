export type OpenedSamples = {
  sample_ids: number[]; task_id?: number; method_version_id: number; warning?: string
  file_group?: string; full_time_source_id?: string
}
export type OpenedOutput = {
  run_id: number; source_id: string; source_record_ids: string[]; curve_snapshot_ids: number[]
  method_version_id: number; calculation_profile: 'legacy_2_0_2' | 'modern_v1'
}

export function combineSamples(files: OpenedSamples[]): OpenedSamples {
  const method = files[0]?.method_version_id
  if (files.some(file => file.method_version_id !== method)) throw new Error('请选择同一方法版本的样品文件')
  const ids = files.flatMap(file => file.sample_ids)
  // A large batch opens in the analysis picker. The existing 200-record limit
  // still applies when starting a run, without dropping part of the file.
  if (!ids.length || (files.length > 1 && ids.length > 200)) throw new Error('每批请打开 1 至 200 条样品记录')
  if (new Set(ids).size !== ids.length) throw new Error('所选文件包含重复的样品记录，请核对后重试')
  const warnings = new Set(files.map(file => file.warning).filter(Boolean))
  return { sample_ids: ids, method_version_id: method, warning: [...warnings].join('；') }
}
