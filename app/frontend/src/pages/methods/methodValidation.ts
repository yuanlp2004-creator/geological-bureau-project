import { ApiError, type MethodValidationIssue, type SpectralLineInput } from '../../api'
import { placePoints } from './StandardPointsGrid'

export function methodValidationIssues(error: unknown): MethodValidationIssue[] {
  if (!(error instanceof ApiError)) return []
  const issues = (error.details as { validation_errors?: unknown } | undefined)?.validation_errors
  return Array.isArray(issues) ? issues.filter((issue): issue is MethodValidationIssue =>
    typeof issue?.field === 'string' && typeof issue?.code === 'string' && typeof issue?.message === 'string') : []
}

export function lineIssueIndex(path: string): number | undefined {
  const match = /^lines\.(\d+)(?:\.|$)/.exec(path)
  return match ? Number(match[1]) : undefined
}

export function lineIssueFields(issue: MethodValidationIssue, lineIndex: number) {
  const prefix = `lines.${lineIndex}.`
  return [issue.field, issue.related_field].flatMap(path =>
    typeof path === 'string' && path.startsWith(prefix) ? [path.slice(prefix.length)] : [])
}

const numberLabels: Record<string, string> = {
  wavelength_nm: '理论波长', actual_wavelength_nm: '实际波长', priority: '优先级',
  scan_width_points: '扫描点数', background_offset_points: '背景位置', peak_width_points: '计算点数',
  decimal_places: '小数位数', lower_peak: '最低峰值', minimum_peak_ratio: '最小倍数',
  valid_range_min: '有效范围下限', valid_range_max: '有效范围上限', over_limit_tolerance_percent: '超差容限'
}

export function describeLineIssue(issue: MethodValidationIssue, lineIndex: number, line: SpectralLineInput, imported: boolean) {
  const paths = lineIssueFields(issue, lineIndex)
  const slots = placePoints(line.standard_points, imported)
  const fields = paths.map(path => {
    const point = /^standard_points\.(\d+)\.(?:value|name)$/.exec(path)
    if (!point) return path
    const slot = slots.indexOf(Number(point[1]))
    return slot < 0 ? 'standard_points' : `standard_points.${slot}`
  })
  const cells = fields.flatMap(field => {
    const slot = /^standard_points\.(\d+)$/.exec(field)
    return slot ? [Number(slot[1])] : []
  }).sort((a, b) => a - b)
  if (issue.code === 'standard_value_duplicate' && cells.length === 2) {
    return { message: `标准点 S${cells[0]} 和 S${cells[1]} 的数值重复`, fields }
  }
  if (issue.code === 'standard_name_duplicate' && cells.length === 2) {
    return { message: `标准点 S${cells[0]} 和 S${cells[1]} 的名称重复，请在标准点详情中修改`, fields }
  }
  if (issue.code === 'standard_value_invalid' && cells.length === 1) {
    return { message: issue.message.replace(/^标准点/, `标准点 S${cells[0]}`), fields }
  }
  const label = numberLabels[paths[0]]
  const numericIssue = ['number_required', 'integer_required', 'below_minimum', 'above_maximum'].includes(issue.code)
  return { message: label && numericIssue ? `${label}${issue.message}` : issue.message, fields }
}
