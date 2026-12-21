type Source = { sample_name_original?: string | null; capture_name?: string | null }

// 仅对变更过的号标注来历。空串代表当时未编号，缺少字段代表历史记录未提供原号。
export function sampleNumberLabel(name: string | null | undefined, source?: Source) {
  const original = source?.sample_name_original
  const capture = source?.capture_name
  const labels = []
  if (original != null && original !== (name ?? '')) labels.push(`原号 ${original || '未编号'}`)
  if (capture != null && capture !== name && capture !== original) labels.push(`摄谱号 ${capture || '未编号'}`)
  return labels.length ? `${name || '未编号'}（${labels.join('，')}）` : name ?? ''
}
