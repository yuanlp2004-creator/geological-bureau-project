import { useRef } from 'react'
import type { CurrentMethodState } from '../api'
import { navigationAvailability, type NavigationEntry } from '../navigation'
import type { MethodShortcutAction } from '../pages/methods/methodShortcuts'
import { FunctionIcon, type FunctionIconName } from '../components/FunctionIcon'
import { useButtonShortcuts } from '../components/useButtonShortcuts'

type Shortcut = {
  name: string
  icon: FunctionIconName
  page: NavigationEntry['page']
  key: string
  view?: string
  action?: MethodShortcutAction
}

// Image indices and meanings come from FmMain.dfm / AcmMain.ActionBars.
const groups: { name: string; items: Shortcut[] }[] = [
  { name: '方法操作', items: [
    { name: '新建方法', key: 'N', icon: 'new-method', page: 'methods', action: 'create' },
    { name: '打开方法', key: 'O', icon: 'open-method', page: 'methods', action: 'open' },
    { name: '方法另存为', key: 'S', icon: 'save-as', page: 'methods', action: 'copy' }
  ] },
  { name: '参数设置', items: [
    { name: '方法参数', key: 'M', icon: 'conditions', page: 'methods', view: 'conditions' },
    { name: '分析谱线', key: 'L', icon: 'lines', page: 'methods', view: 'lines' }
  ] },
  { name: '样品流程', items: [
    { name: '预录样号', key: 'I', icon: 'samples', page: 'samples' },
    { name: '样品摄谱', key: 'C', icon: 'acquisition', page: 'sample-acquisition' },
    { name: '样品分析', key: 'A', icon: 'analysis', page: 'analysis' }
  ] }
]

export function QuickAccessBar({ entries, permissions, currentMethod, activeEntry, onNavigate, onMethodShortcut }: {
  entries: NavigationEntry[]
  permissions: string[]
  currentMethod: CurrentMethodState | null
  activeEntry?: NavigationEntry
  onNavigate: (entry: NavigationEntry) => void | Promise<boolean>
  onMethodShortcut: (action: MethodShortcutAction) => void | Promise<boolean>
}) {
  const toolbar = useRef<HTMLElement>(null)
  useButtonShortcuts(toolbar)
  const visibleGroups = groups.map(group => ({ ...group, items: group.items.flatMap(shortcut => {
    const entry = entries.find(item => item.page === shortcut.page &&
      (shortcut.page !== 'methods' || item.view === (shortcut.view ?? 'conditions')))
    if (!entry || (shortcut.action && !permissions.includes('methods.write'))) return []
    return [{ shortcut, entry }]
  }) })).filter(group => group.items.length > 0)
  if (visibleGroups.length === 0) return null
  return (
    <nav ref={toolbar} className="quick-access-bar" aria-label="常用快捷方式">
      {visibleGroups.map(group => (
          <div className="quick-access-group" role="group" aria-label={group.name} key={group.name}>
            {group.items.map(({ shortcut, entry }) => {
              const availability = navigationAvailability(entry, currentMethod)
              return (
                <span key={shortcut.name} title={shortcut.name}>
                  <button type="button" className="quick-access-button" aria-label={shortcut.name}
                    aria-description={availability.reason ?? undefined}
                    aria-keyshortcuts={`Control+${shortcut.key}`}
                    disabled={availability.disabled}
                    aria-current={!shortcut.action && activeEntry?.key === entry.key ? 'page' : undefined}
                    onClick={() => shortcut.action ? onMethodShortcut(shortcut.action) : onNavigate(entry)}>
                    <FunctionIcon name={shortcut.icon} size={20} />
                  </button>
                </span>
              )
            })}
          </div>
        ))}
    </nav>
  )
}
