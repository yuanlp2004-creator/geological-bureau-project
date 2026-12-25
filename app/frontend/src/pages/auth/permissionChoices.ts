const compatibilityGroups = new Set(['hardware-acquisition', 'mercury-calibration', 'results'])
const availableCompatibilityKeys = ['hardware-acquisition.read', 'hardware-acquisition.execute', 'mercury-calibration.read']

export function isCompatibilityPermission(key: string): boolean {
  return compatibilityGroups.has(key.split('.')[0])
}

// 后台兼容权限不参与桌面角色展示或模板复制。
export function isDesktopPermission(key: string): boolean {
  return key !== 'audit.read'
}

export function isAvailablePermission(key: string): boolean {
  return isDesktopPermission(key) && (!isCompatibilityPermission(key) || availableCompatibilityKeys.includes(key))
}

export function selectablePermissions(keys: string[], retainedKeys: string[] = []): string[] {
  return [...new Set([...keys.filter(isAvailablePermission), ...retainedKeys.filter(isDesktopPermission)])]
}
