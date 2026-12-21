export type SampleSemanticRole = 'standard' | 'control' | 'neutral'

export const sampleRoleLabels = { standard: '标样', control: '管理样', neutral: '' } satisfies Record<SampleSemanticRole, string>

type MethodStandardLine = {
  enabled?: boolean
  line_type?: string
  standard_points?: readonly { name: string; value: number; active: boolean }[]
}

export function extractMethodStandardNames(lines: readonly MethodStandardLine[] = []): ReadonlySet<string> {
  const names = new Set<string>()
  for (const line of lines) {
    if (line.enabled === false || (line.line_type && line.line_type !== 'analysis')) continue
    // 停用标准点只影响拟合。采集、分析仍按已启用分析线的标准点名称识别样品。
    for (const [index, point] of (line.standard_points ?? []).entries()) {
      if (!Number.isFinite(point?.value) || typeof point.name !== 'string') continue
      const name = (point.name || `S${index + 1}`).trim()
      if (name) names.add(name.toUpperCase())
    }
  }
  return names
}

export type SampleRoleEvidence = {
  explicitManagementTask?: boolean
  qualityManagementSample?: boolean
  sourceKind?: string
  sampleNumbering?: boolean
  preRecorded?: boolean
}

const reservedStandard = /^S(?:[0-9]|1[0-5])$/i

export function acquisitionSourceKind(source?: { sample_kind: string; sample_name: string }, qualityKind?: string): string | undefined {
  // 已生成质控组时，报告采用该组的正式身份。采后改号不使用原质控组。
  if (qualityKind) return qualityKind
  // 早期临时任务曾把任意 S 前缀当成标准，缺少方法证据时只认保留号。
  const name = source?.sample_name.trim() ?? ''
  return source?.sample_kind === 'standard' && (!/^s/i.test(name) || reservedStandard.test(name)) ? 'standard' : undefined
}

export function resolveSampleSemanticRole({
  name, methodStandardNames, explicitManagementTask, qualityManagementSample, sourceKind, sampleNumbering, preRecorded,
}: SampleRoleEvidence & { name: string; methodStandardNames?: ReadonlySet<string> }): SampleSemanticRole {
  const trimmed = name.trim()
  // The numbered quality branch infers both flags from the assigned name.
  if (explicitManagementTask === true || (!sampleNumbering && qualityManagementSample === true)) return 'control'
  if ((!sampleNumbering && (sourceKind === 'standard' || preRecorded && reservedStandard.test(trimmed))) ||
    (trimmed && methodStandardNames?.has(trimmed.toUpperCase()))) return 'standard'
  return 'neutral'
}
