import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import {
  Activity,
  ArrowUpCircle,
  BarChart3,
  ChevronRight,
  CircleHelp,
  LayoutDashboard,
  PanelLeftClose,
  PanelLeftOpen,
  Settings2,
  SlidersHorizontal,
  Wrench,
} from 'lucide-react'
import type { KeyboardEvent as ReactKeyboardEvent, MouseEvent as ReactMouseEvent } from 'react'
import { type CurrentMethodState } from '../api'
import { AppIcon } from '../components/AppIcon'
import { FunctionIcon, iconForEntry } from '../components/FunctionIcon'
import { groupedNavigation, navigationAvailability, type NavigationEntry, type NavigationGroupId } from '../navigation'

const navigationGroupIcons = {
  workspace: LayoutDashboard,
  methods: SlidersHorizontal,
  'analysis-tests': Activity,
  data: BarChart3,
  tools: Wrench,
  system: Settings2,
  help: CircleHelp,
} satisfies Record<NavigationGroupId, typeof Activity>

export function Sidebar({
  activeEntry,
  entries,
  onNavigate,
  currentMethod,
  version,
  updateVersion,
  onUpdate,
  showStatusBar,
  collapsed,
  focusMode,
  onToggleCollapsed,
  onToast
}: {
  activeEntry?: NavigationEntry
  entries: NavigationEntry[]
  onNavigate: (entry: NavigationEntry) => void | Promise<boolean>
  currentMethod: CurrentMethodState | null
  version?: string
  updateVersion?: string
  onUpdate: () => void
  showStatusBar: boolean
  collapsed: boolean
  focusMode: boolean
  onToggleCollapsed: () => void
  onToast: (message: string) => void
}) {
  const [hoveredGroup, setHoveredGroup] = useState<NavigationGroupId | null>(null)
  const [pinnedGroup, setPinnedGroup] = useState<NavigationGroupId | null>(null)
  const sidebarRef = useRef<HTMLElement>(null)
  const navigationPanelRef = useRef<HTMLDivElement>(null)
  const openTimer = useRef<number | null>(null)
  const closeTimer = useRef<number | null>(null)
  const groups = useMemo(() => groupedNavigation(entries), [entries])
  const openGroup = pinnedGroup ?? hoveredGroup
  const opened = groups.find((group) => group.id === openGroup)

  useLayoutEffect(() => {
    const panel = navigationPanelRef.current
    if (!panel) return
    const keepInWindow = () => {
      panel.style.marginTop = '0px'
      const bounds = panel.getBoundingClientRect()
      const offset = Math.max(8 - bounds.top, Math.min(0, window.innerHeight - 8 - bounds.bottom))
      panel.style.marginTop = `${offset}px`
    }
    keepInWindow()
    const observer = new ResizeObserver(keepInWindow)
    observer.observe(panel)
    window.addEventListener('resize', keepInWindow)
    return () => {
      observer.disconnect()
      window.removeEventListener('resize', keepInWindow)
    }
  }, [opened?.id, collapsed])

  const clearTimers = useCallback(() => {
    if (openTimer.current !== null) window.clearTimeout(openTimer.current)
    if (closeTimer.current !== null) window.clearTimeout(closeTimer.current)
    openTimer.current = null
    closeTimer.current = null
  }, [])
  const scheduleOpen = (group: NavigationGroupId) => {
    if (pinnedGroup) return
    if (closeTimer.current !== null) window.clearTimeout(closeTimer.current)
    openTimer.current = window.setTimeout(() => setHoveredGroup(group), 250)
  }
  const scheduleClose = () => {
    if (openTimer.current !== null) window.clearTimeout(openTimer.current)
    if (!pinnedGroup) closeTimer.current = window.setTimeout(() => setHoveredGroup(null), 200)
  }
  const closeMenu = useCallback(() => {
    clearTimers()
    setHoveredGroup(null)
    setPinnedGroup(null)
  }, [clearTimers])
  const toggleGroup = (group: NavigationGroupId) => {
    clearTimers()
    setHoveredGroup(null)
    setPinnedGroup((current) => (current === group ? null : group))
  }
  const activate = async (entry: NavigationEntry) => {
    const availability = navigationAvailability(entry, currentMethod)
    if (availability.disabled) {
      onToast(availability.reason ?? '当前入口不可用')
      return
    }
    if (await onNavigate(entry) === false) return
    if (!pinnedGroup) setHoveredGroup(null)
  }
  const focusFirstEntry = (group: NavigationGroupId) => {
    clearTimers()
    setPinnedGroup(group)
    setHoveredGroup(null)
    window.setTimeout(
      () => document.querySelector<HTMLButtonElement>(`#navigation-panel-${group} .navigation-entry`)?.focus(),
      0
    )
  }
  const resetKeyboardFocusOnMouseDown = (event: ReactMouseEvent<HTMLButtonElement>) => {
    if (event.button !== 0) return
    event.preventDefault()
    const focusedElement = document.activeElement
    // 标准点数值和名称在失焦时才写入方法草稿，须在点击导航的未保存检查之前提交。
    if (focusedElement instanceof HTMLElement && (sidebarRef.current?.contains(focusedElement)
      || focusedElement.matches('.methods-page [data-line-field="standard_points"] input'))) {
      focusedElement.blur()
    }
  }
  const handleGroupKey = (event: ReactKeyboardEvent<HTMLButtonElement>, group: NavigationGroupId) => {
    if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
      event.preventDefault()
      focusFirstEntry(group)
    }
    if (event.key === 'Escape' && openGroup === null) closeMenu()
  }
  const handleEntryKey = (event: ReactKeyboardEvent<HTMLButtonElement>) => {
    const buttons = Array.from(
      event.currentTarget.closest('.navigation-panel')?.querySelectorAll<HTMLButtonElement>('.navigation-entry') ?? []
    )
    const index = buttons.indexOf(event.currentTarget)
    if (event.key === 'ArrowDown') {
      event.preventDefault()
      buttons[(index + 1) % buttons.length]?.focus()
    }
    if (event.key === 'ArrowUp') {
      event.preventDefault()
      buttons[(index - 1 + buttons.length) % buttons.length]?.focus()
    }
  }

  useEffect(() => {
    if (openGroup === null || focusMode) return
    const handleEscape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      event.preventDefault()
      const sidebar = sidebarRef.current
      const groupTrigger = sidebar?.contains(document.activeElement)
        ? sidebar.querySelector<HTMLButtonElement>(`[data-navigation-group="${openGroup}"]`)
        : null
      closeMenu()
      groupTrigger?.focus()
    }
    window.addEventListener('keydown', handleEscape)
    return () => window.removeEventListener('keydown', handleEscape)
  }, [openGroup, closeMenu, focusMode])

  useEffect(() => {
    if (focusMode) closeMenu()
  }, [focusMode, closeMenu])

  useEffect(() => {
    const outside = (event: PointerEvent) => {
      if (!sidebarRef.current?.contains(event.target as Node)) closeMenu()
    }
    document.addEventListener('pointerdown', outside)
    return () => {
      document.removeEventListener('pointerdown', outside)
      clearTimers()
    }
  }, [clearTimers, closeMenu])

  const toggleLabel = collapsed ? '展开导航栏' : '折叠导航栏'
  return (
    <aside className={`sidebar${collapsed ? ' is-collapsed' : ''}`} data-collapsed={collapsed} ref={sidebarRef}>
      <div className="brand">
        <AppIcon className="brand-mark" />
        <div>
          <strong>GeoSpectrum</strong>
          <span>地质光谱分析平台</span>
        </div>
      </div>
      <div className="sidebar-heading">
        <div className="sidebar-section-label">功能导航</div>
        <button type="button" className="sidebar-toggle" aria-label={toggleLabel} aria-expanded={!collapsed}
          title={toggleLabel} onClick={() => { closeMenu(); onToggleCollapsed() }}>
          {collapsed ? <PanelLeftOpen size={16} aria-hidden="true" /> : <PanelLeftClose size={16} aria-hidden="true" />}
        </button>
      </div>
      <div
        className="navigation-shell"
        onMouseEnter={() => {
          if (closeTimer.current !== null) window.clearTimeout(closeTimer.current)
        }}
        onMouseLeave={scheduleClose}
      >
        <nav className="nav-list" aria-label="业务域导航">
          {groups.map((group) => {
            const Icon = navigationGroupIcons[group.id]
            const direct = group.id === 'workspace' ? group.entries[0] : null
            const active = activeEntry?.group === group.id
            const groupOpened = opened?.id === group.id && group.id !== 'workspace'
            return (
              <div key={group.id} className={`navigation-group-item ${groupOpened ? 'open' : ''}`}>
                <button
                  type="button"
                  data-navigation-group={group.id}
                  className={`nav-item navigation-group ${active ? 'active' : ''} ${openGroup === group.id ? 'open' : ''}`}
                  aria-label={group.label}
                  aria-expanded={direct ? undefined : openGroup === group.id}
                  aria-controls={direct ? undefined : `navigation-panel-${group.id}`}
                  aria-current={direct && active ? 'page' : undefined}
                  onMouseEnter={() => scheduleOpen(group.id)}
                  onMouseDown={resetKeyboardFocusOnMouseDown}
                  onClick={() => (direct ? activate(direct) : toggleGroup(group.id))}
                  onKeyDown={direct ? undefined : (event) => handleGroupKey(event, group.id)}
                  title={`${group.label} · ${group.description}`}
                >
                  <Icon size={16} strokeWidth={1.75} className="navigation-group-icon" aria-hidden="true" />
                  <span>{group.label}</span>
                  {!direct && <ChevronRight size={14} className="navigation-chevron" aria-hidden="true" />}
                </button>
                {groupOpened && (
                  <div
                    ref={navigationPanelRef}
                    id={`navigation-panel-${group.id}`}
                    className="navigation-panel"
                    role="menu"
                    aria-label={group.label}
                    onMouseEnter={() => {
                      if (closeTimer.current !== null) window.clearTimeout(closeTimer.current)
                    }}
                  >
                    <div className="navigation-panel-scroll">
                      {group.entries.map((entry, index) => {
                        const previous = group.entries[index - 1]
                        const availability = navigationAvailability(entry, currentMethod)
                        const sectionChanged = entry.section_label && entry.section_label !== previous?.section_label
                        const subtitle = availability.reason ?? entry.description
                        return (
                          <div key={entry.key}>
                            {sectionChanged && <div className="navigation-section-label">{entry.section_label}</div>}
                            <button
                              type="button"
                              role="menuitem"
                              className={`navigation-entry ${activeEntry?.key === entry.key ? 'active' : ''} ${availability.disabled ? 'disabled' : ''}`}
                              aria-current={activeEntry?.key === entry.key ? 'page' : undefined}
                              aria-disabled={availability.disabled}
                              title={subtitle}
                              onMouseDown={resetKeyboardFocusOnMouseDown}
                              onKeyDown={handleEntryKey}
                              onClick={() => activate(entry)}
                            >
                              <FunctionIcon name={iconForEntry(entry)} size={20} />
                              <span>
                                <strong>{entry.label}</strong>
                                {subtitle && <small>{subtitle}</small>}
                              </span>
                              {entry.status === 'deferred_external' && <em>需真实设备</em>}
                              <ChevronRight size={13} />
                            </button>
                          </div>
                        )
                      })}
                    </div>
                  </div>
                )}
              </div>
            )
          })}
        </nav>
      </div>
      <div className="sidebar-spacer" />
      {updateVersion && <button type="button" className="sidebar-update" title={`更新至 v${updateVersion}`}
        aria-label={`更新至 v${updateVersion}`} onClick={() => { closeMenu(); onUpdate() }}>
        <ArrowUpCircle size={18} aria-hidden="true" />
        {!collapsed && <><strong>更新</strong><span>v{updateVersion}</span></>}
      </button>}
      {showStatusBar && (
        <div className="sidebar-footer">
          <span>桌面基础</span>
          {version && <span>v{version}</span>}
        </div>
      )}
    </aside>
  )
}
