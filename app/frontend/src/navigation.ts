import type { Capability, CurrentMethodState } from './api'
import { manifestPages } from './manifestPages.generated.ts'

/** 根据后端清单推导可见导航及其运行期可用状态。 */

const compatibilityPages = ['mercury-calibration'] as const
export type Page = (typeof manifestPages)[number] | (typeof compatibilityPages)[number]

export type NavigationGroupId = 'workspace' | 'methods' | 'analysis-tests' | 'data' | 'tools' | 'system' | 'help'
export type NavigationContext = 'none' | 'current_method' | 'current_method_exp_seg' | 'page_scoped'
export type NavigationStatus = 'normal' | 'deferred_external'

export type NavigationEntry = {
  key: string
  group: NavigationGroupId
  section_label: string
  label: string
  description: string
  page: Page
  view: string | null
  required_any: string[]
  order: number
  status: NavigationStatus
  required_context: NavigationContext
}

export type NavigationGroup = {
  id: NavigationGroupId
  label: string
  order: number
  description: string
}

export type NavigationAvailability = {
  disabled: boolean
  reason: string | null
}

export const navigationGroups: NavigationGroup[] = [
  { id: 'workspace', label: '工作台', order: 10, description: '运行状态与常用操作' },
  { id: 'methods', label: '光谱方法', order: 20, description: '方法管理、参数、谱线与打印' },
  { id: 'analysis-tests', label: '分析测试', order: 40, description: '准备、摄谱、查看、分析与质控' },
  { id: 'data', label: '数据处理', order: 50, description: '重新计算、打印与导出' },
  { id: 'tools', label: '工具', order: 60, description: '设备校准与旧版迁移' },
  { id: 'system', label: '系统管理', order: 70, description: '用户权限与数据维护' },
  { id: 'help', label: '帮助', order: 80, description: '离线帮助与软件信息' }
]

const validGroups = new Set(navigationGroups.map((group) => group.id))
const validPages: ReadonlySet<string> = new Set([...manifestPages, ...compatibilityPages])

function isPage(value: string): value is Page {
  return validPages.has(value)
}

export function navigationEntries(capabilities: Capability[], permissions: string[]): NavigationEntry[] {
  // 可见性属于授权决策：当前角色无权读取的入口直接省略。
  // 临时的方法或页面前置条件由 navigationAvailability 单独处理，
  // 让用户能够看到已获授权的操作为何暂不可用。
  const keys = new Set<string>()
  const entries: NavigationEntry[] = []
  for (const capability of capabilities) {
    for (const raw of capability.navigation_entries ?? []) {
      if (!validGroups.has(raw.group) || keys.has(raw.key) || !isPage(raw.page)) continue
      if (!raw.required_any.some((permission) => permissions.includes(permission))) continue
      keys.add(raw.key)
      entries.push({ ...raw, page: raw.page })
    }
  }
  return entries.sort((left, right) => left.order - right.order || left.key.localeCompare(right.key))
}

function currentMethodUsesFullInterval(currentMethod: CurrentMethodState | null): boolean {
  const conditions = currentMethod?.referenced_version?.conditions
  return conditions?.angle_exposures?.some((exposure) => exposure.storage_mode === 'full_interval') === true
}

/** Restore controls for a running device without starting a new operation. */
export function deviceControlEntry(entries: NavigationEntry[], permissions: string[], owner: string | null) {
  if (owner === 'alignment' && permissions.includes('devices.execute'))
    return entries.find(item => item.page === 'acquisition' && item.view === 'alignment')
  if (owner === 'dispersion' && permissions.includes('dispersion.execute'))
    return entries.find(item => item.page === 'dispersion' && !item.view)
  if ((owner === 'sample-acquisition' || owner === 'evaporation-acquisition') && permissions.includes('acquisition.execute'))
    return entries.find(item => item.page === owner && !item.view)
  return undefined
}

function currentMethodUnavailableReason(currentMethod: CurrentMethodState | null): string | null {
  if (currentMethod?.method_id == null) return '请先选择已发布的当前方法'
  if (currentMethod.status !== 'active' || currentMethod.action_state !== 'idle') {
    return '当前方法已停用，请先重新打开或选择其他已发布方法'
  }
  return null
}

export function navigationAvailability(
  entry: NavigationEntry,
  currentMethod: CurrentMethodState | null
): NavigationAvailability {
  // 此处只负责界面反馈，不构成安全强制；对应 API 路由仍会自行检查权限和领域状态。
  if (entry.required_context === 'current_method') {
    const reason = currentMethodUnavailableReason(currentMethod)
    if (reason) return { disabled: true, reason }
  }
  if (entry.required_context === 'current_method_exp_seg') {
    const reason = currentMethodUnavailableReason(currentMethod)
    if (reason) return { disabled: true, reason }
    if (!currentMethodUsesFullInterval(currentMethod)) return { disabled: true, reason: '当前方法未启用全时保存模式' }
  }
  return { disabled: false, reason: null }
}

export function entryForPage(
  entries: NavigationEntry[],
  page: Page,
  preferredView?: string | null
): NavigationEntry | undefined {
  return (
    entries.find((entry) => entry.page === page && entry.view === (preferredView ?? null)) ??
    entries.find((entry) => entry.page === page && entry.view == null) ??
    entries.find((entry) => entry.page === page)
  )
}

export function groupedNavigation(entries: NavigationEntry[]): Array<NavigationGroup & { entries: NavigationEntry[] }> {
  return navigationGroups
    .map((group) => ({ ...group, entries: entries.filter((entry) => entry.group === group.id) }))
    .filter((group) => group.entries.length > 0)
}
