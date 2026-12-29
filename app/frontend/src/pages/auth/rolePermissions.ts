import type { Capability, ManagedRole, ManagedUser } from '../../api'

const compatibilityGroups = new Set(['hardware-acquisition', 'mercury-calibration', 'results'])
const activeCompatibilityKeys = new Set(['hardware-acquisition.read', 'hardware-acquisition.execute', 'mercury-calibration.read'])

export function isActivePermission(key: string): boolean {
  return !compatibilityGroups.has(key.split('.')[0]) || activeCompatibilityKeys.has(key)
}

// 现有账号的历史角色仍可查阅，但不能分配给新账号。
export function desktopRoles(roles: ManagedRole[], users: ManagedUser[]) {
  const assigned = new Set(users.flatMap(user => user.role_ids))
  return roles
    .filter(role => role.built_in || assigned.has(role.id))
    .map(role => ({
      ...role,
      permission_keys: role.permission_keys.filter(key => key !== 'audit.read' && key !== 'roles.write')
    }))
}

const groups: Record<string, string> = {
  settings: '分析与屏幕参数', 'runtime-events': '运行信息', users: '用户管理',
  methods: '方法与谱线', migration: '旧方法迁移', 'spectrum-migration': '旧谱图迁移',
  'result-migration': '旧结果迁移', spectra: '谱图查看', samples: '样号与样品队列', results: '历史分析结果',
  devices: '设备调试', dispersion: '色散摄谱与曲线', acquisition: '蒸发与样品摄谱',
  'hardware-acquisition': '历史转角任务', 'mercury-calibration': '历史汞灯校准', analysis: '分析与标准曲线',
  postprocessing: '数据后处理', reports: '报告', maintenance: '数据维护', help: '帮助', about: '关于软件',
  activation: '软件激活', support: '模块远程诊断'
}

const actions: Record<string, string> = {
  read: '查看', write: '编辑', execute: '执行', export: '导出', print: '打印',
  intervene: '慢进人工干预', quality: '重复性质控', curve: '标准曲线调整'
}
const permissionActions: Record<string, string> = {
  'methods.write': '新增、编辑与删除',
  'analysis.execute': '测量与分析',
  'dispersion.execute': '执行色散摄谱',
  'acquisition.execute': '执行样品与蒸发摄谱',
  'hardware-acquisition.execute': '转存已确认的分析样品',
  'activation.manage': '查看状态与导入授权',
  'support.manage': '开启与结束诊断共享'
}

function permissionAction(key: string): string {
  const action = key.split('.').slice(1).join('.')
  return permissionActions[key] ?? actions[action] ?? action
}
export function permissionGroupLabel(key: string, capabilities: Capability[]): string {
  const prefix = key.split('.')[0]
  return groups[prefix] ?? capabilities.find((item) => item.permissions.includes(key))?.title ?? prefix
}
export function permissionLabel(key: string, capabilities: Capability[]): string {
  return `${permissionGroupLabel(key, capabilities)}：${permissionAction(key)}${isActivePermission(key) ? '' : '（已退役）'}`
}
