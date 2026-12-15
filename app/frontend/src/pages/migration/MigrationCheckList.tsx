import { Clock3, X } from 'lucide-react'

const labels: Record<string, string> = {
  header_known: '文件头识别', metadata_complete: '元数据完整性', repeat_counts_valid: '重复次数',
  matrix_shape_valid: '矩阵行列', matrix_values_finite: '矩阵数值', source_unchanged: '源文件未改变',
  sources_unchanged: '源文件未改变', hashes_verified: '文件指纹', read_only: '只读校验',
  atomic_commit: '整批提交', required_tables_present: '必需数据表', method_burn_pairing: '方法和激发条件对应',
  method_dispersion_pairing: '方法和色散对应', method_dispersion_blob_pairing: '方法和色散系数对应',
  line_references_resolved: '谱线引用', blob_hashes_verified: '二进制数据指纹', target_validation_passed: '写入结果',
  idempotency_guarded: '防止重复导入', format_supported: '文件格式', record_shapes_valid: '记录结构',
  little_endian_decoded: '小端序解码', ccd_mapping_valid: 'CCD 映射', streaming_blobs: '分块读取',
  bad_frames_marked_without_replacement: '坏帧已标记并保留',
}

export function MigrationCheckList({ checks, status }: { checks: Record<string, boolean | null>; status?: string }) {
  const entries = Object.entries(checks)
  const other = entries.filter(([, value]) => value !== true)
  const row = ([key, value]: [string, boolean | null]) => {
    const pending = value === null || (key === 'atomic_commit' && !value && status === 'staged')
    return <div key={key}>
      <span className={pending ? 'pending' : 'fail'}>
        {pending ? <Clock3 size={13} /> : <X size={13} />}
      </span>
      <div>{labels[key] || key}</div>
      <strong>{pending ? '待提交' : '失败'}</strong>
    </div>
  }
  if (!entries.length) return <p>未记录校验明细</p>
  return <>
    {other.length > 0 && <div className="migration-check-list">{other.map(row)}</div>}
    {entries.length > other.length && <p className="field-hint">已通过 {entries.length - other.length} 项检查</p>}
  </>
}
