import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { hardwareLockStore, OpenDeviceRecoveryContext, useHardwareLock } from '../stores/hardwareLockStore'
import { AlertTriangle, CheckCircle2, Info, CircleX, X } from 'lucide-react'
import {
  api,
  type About,
  type AuthUser,
  type Capability,
  type CurrentMethodState,
  type Settings
} from '../api'
import { retryInitialRead } from '../api/client'
import type { AnalysisRun } from '../api'
import type { ReportSource } from '../pages/reports/ReportBuilder'
import { deviceControlEntry, entryForPage, navigationAvailability, navigationEntries, type NavigationEntry, type Page } from '../navigation'
import { type ToastNotice, feedbackMessage, feedbackToneFor } from './feedback'
import { ErrorPage, StartupScreen } from './StatusPages'
import { PageHeading } from '../components/PageHeading'
import { iconForEntry } from '../components/FunctionIcon'
import { MessagePanel } from '../components/MessagePanel'
import { RenderProfilerProbe } from '../components/RenderProfiler'
import { runtimeEventsStore } from '../stores/runtimeEventsStore'
import { deviceStatusStore } from '../stores/deviceStatusStore'
import { shellLayoutStore, useShellLayout } from '../stores/shellLayoutStore'
import { themeStore, useTheme } from '../stores/themeStore'
import type { CSSProperties } from 'react'
import { Sidebar } from './Sidebar'
import { useUpdates } from '../platform/updates'
import { UpdateDialog } from '../components/SoftwareUpdate'
import { Header } from './Header'
import { ConnectionTestRecovery } from './ConnectionTestRecovery'
import { ActionConfirmation, ConfirmationContext, useConfirmationHost } from '../components/ActionConfirmation'
import { createNavigationGuard, type DirtyGuard, type GuardNavigation, type RegisterDirtyGuard } from './navigationGuard'
import { WorkspaceOpenMethodDialog } from '../pages/methods/OpenMethodDialog'
import type { MethodShortcutAction, MethodShortcutRequest } from '../pages/methods/methodShortcuts'
import { permissionScopeKey } from '../stores/workbenchStore'
import { workspacePages, type WorkspaceTarget } from './workspacePages'
import { ScreenWidthContext } from '../components/screenCalibration'

const refreshTargetKey = 'geospectrum.refresh-target'
type RefreshTarget = Pick<WorkspaceTarget, 'key' | 'view' | 'spectrumFileGroup' | 'spectrumRecordId'>

function readRefreshTarget(userId: number): RefreshTarget | null {
  try {
    const saved = JSON.parse(window.sessionStorage.getItem(refreshTargetKey) ?? 'null')
    if (saved?.userId !== userId || typeof saved.key !== 'string') return null
    return {
      key: saved.key,
      view: typeof saved.view === 'string' ? saved.view : null,
      spectrumFileGroup: typeof saved.spectrumFileGroup === 'string' ? saved.spectrumFileGroup : undefined,
      spectrumRecordId: typeof saved.spectrumRecordId === 'string' ? saved.spectrumRecordId : undefined,
    }
  } catch {
    return null
  }
}

export function WorkspaceApp({ token, user, onLogout, onCurrentMethodObserved }: {
  token: string
  user: AuthUser
  onLogout: (passwordResetFor?: string) => void
  onCurrentMethodObserved: (method: CurrentMethodState | null) => void
}) {
  const theme = useTheme()
  const [target, setTarget] = useState<WorkspaceTarget>({
    page: 'workspace',
    key: 'workspace.overview',
    view: null,
    entryView: null,
    explicitView: false,
    navigationId: 0
  })
  const [refreshTarget, setRefreshTarget] = useState(() => readRefreshTarget(user.id))
  const [dockHeight, setDockHeight] = useState(28)
  const { sidebarCollapsed, informationExpanded, focusMode } = useShellLayout(user.id)
  const canReadEvents = user.permissions.includes('runtime-events.read')
  const canReadDevices = user.permissions.includes('devices.read')
  const canWriteMethods = user.permissions.includes('methods.write')
  const [settings, setSettings] = useState<Settings | null>(null)
  const [pageActionsTarget, setPageActionsTarget] = useState<HTMLDivElement | null>(null)
  const [about, setAbout] = useState<About | null>(null)
  const [capabilities, setCapabilities] = useState<Capability[]>([])
  const [health, setHealth] = useState<'online' | 'offline'>('offline')
  const [workspaceLoaded, setWorkspaceLoaded] = useState(false)
  const updates = useUpdates(user.id, workspaceLoaded && user.permissions.includes('about.read'))
  const [currentMethod, setCurrentMethod] = useState<CurrentMethodState | null>(null)
  useLayoutEffect(() => onCurrentMethodObserved(currentMethod), [currentMethod, onCurrentMethodObserved])
  const currentMethodRevision = useRef(0)
  const [methodDialogToken, setMethodDialogToken] = useState<string | null>(null)
  const [reportSource, setReportSource] = useState<ReportSource | null>(null)
  const [methodShortcut, setMethodShortcut] = useState<MethodShortcutRequest | null>(null)
  const shortcutId = useRef(0)
  const [sampleEntryRequest, setSampleEntryRequest] = useState(0)
  const [recoveryRequest, setRecoveryRequest] = useState(0)
  const openDeviceRecovery = useCallback(() => setRecoveryRequest(current => current + 1), [])
  const rememberAnalysis = useCallback((run: AnalysisRun | null) => setReportSource(previous => {
    if (!run) return previous?.kind === 'analysis' ? null : previous
    return { kind: 'analysis', id: run.id, name: run.name, sampleCount: run.samples.length, status: run.status }
  }), [])
  const [toast, setToast] = useState<ToastNotice | null>(null)
  const [loading, setLoading] = useState(true)
  const showToast = useCallback((message: string) => {
    const text = feedbackMessage(message)
    if (text) setToast({ message: text, tone: feedbackToneFor(text) })
  }, [])
  const entries = useMemo(() => navigationEntries(capabilities, user.permissions), [capabilities, user.permissions])
  const permissionsKey = useMemo(() => permissionScopeKey(user.permissions), [user.permissions])
  const methodVersionId = currentMethod?.referenced_version?.id ?? null
  const workbenchIdentity = { userId: user.id, permissionsKey, methodVersionId }
  const activeEntry =
    entries.find((entry) => entry.key === target.key) ?? entryForPage(entries, target.page, target.view)
  const page = target.page
  useEffect(() => {
    if (page !== 'analysis' && page !== 'reports') setReportSource(null)
  }, [page])
  const hardware = useHardwareLock()
  const returningOwner = page === 'workspace' && target.navigationId === 0 && !hardware.operation &&
    ['debugging', 'turning', 'capturing', 'stop_unconfirmed'].includes(hardware.status) ? hardware.activeOwner : null
  const returningEntry = deviceControlEntry(entries, user.permissions, returningOwner)
  const pageRegistration = workspacePages[page]
  const spectroscopyLock = useRef<string | null>(null)
  const dirtyGuardRef = useRef<DirtyGuard | null>(null)
  const navigationSession = useRef(0)
  const workspaceLoad = useRef<AbortController | null>(null)
  const { confirm, options: confirmation, answer } = useConfirmationHost()
  const [runGuard] = useState(() => createNavigationGuard(message => confirm({
    title: '放弃未保存的修改',
    message,
    confirmLabel: '放弃修改',
    cancelLabel: '继续编辑',
  })))
  const switchBlockedReason = useCallback(() => hardwareLockStore.blockedReason() ?? spectroscopyLock.current, [])
  const canLeave = useCallback(() => {
    // The server retains an identified, taskless handoff or test across navigation and login.
    // Changing the method, installing updates and starting hardware still use the full lock.
    const blocked = hardwareLockStore.canHandOffDeviceRecovery() ? spectroscopyLock.current : switchBlockedReason()
    if (blocked) showToast(blocked)
    return !blocked
  }, [showToast, switchBlockedReason])
  const registerDirtyGuard: RegisterDirtyGuard = useCallback((guard) => {
    dirtyGuardRef.current = guard
    return () => { if (dirtyGuardRef.current === guard) dirtyGuardRef.current = null }
  }, [])
  const guardNavigation: GuardNavigation = useCallback(async (guard, commit) => {
    if (!canLeave()) return false
    const session = navigationSession.current
    try {
      return await runGuard(guard, commit, () => session === navigationSession.current && canLeave())
    } catch (error) {
      showToast(error instanceof Error ? error.message : '无法确认是否放弃修改')
      return false
    }
  }, [canLeave, runGuard, showToast])
  useLayoutEffect(() => () => { navigationSession.current++ }, [token, user.id, permissionsKey])
  const updateSpectroscopyLock = useCallback((reason: string | null) => { spectroscopyLock.current = reason }, [])
  const updateCurrentMethod = useCallback((method: CurrentMethodState) => {
    currentMethodRevision.current++
    setCurrentMethod(method)
  }, [])

  const loadData = useCallback(async (refreshDevices = false) => {
    workspaceLoad.current?.abort()
    const controller = new AbortController()
    workspaceLoad.current = controller
    const { signal } = controller
    const session = navigationSession.current
    const isCurrent = () => !signal.aborted && session === navigationSession.current
    const methodRevision = currentMethodRevision.current
    setLoading(true)
    if (canReadEvents) void runtimeEventsStore.refresh()
    if (refreshDevices && canReadDevices) void hardwareLockStore.reconcile(token)
    const healthCheck = retryInitialRead(async () => {
      const health = await api.health(signal)
      if (health.status !== 'ok') throw new Error('本机服务尚未就绪')
    }, signal)
    const optional = <T,>(request: Promise<T>, apply: (value: T) => void) => request.then((value) => {
      if (isCurrent()) apply(value)
    }, () => undefined)
    try {
      const [manifest] = await Promise.all([
        retryInitialRead(() => api.capabilities(signal), signal),
        healthCheck,
        user.permissions.includes('settings.read') && optional(api.settings(token), setSettings),
        user.permissions.includes('about.read') && optional(api.about(token), setAbout),
        user.permissions.includes('methods.read') && optional(api.currentMethod(token), (method) => {
          if (methodRevision === currentMethodRevision.current) setCurrentMethod(method)
        }),
      ])
      if (!isCurrent()) return
      setCapabilities(manifest.capabilities)
      setHealth('online')
      setWorkspaceLoaded(true)
    } catch {
      if (isCurrent()) setHealth('offline')
    } finally {
      if (isCurrent()) setLoading(false)
      controller.abort()
      if (workspaceLoad.current === controller) workspaceLoad.current = null
    }
  }, [token, user.permissions, canReadEvents, canReadDevices])

  const handleRefresh = async () => {
    if (['unknown', 'capturing', 'testing', 'executing', 'stop_unconfirmed'].includes(hardwareLockStore.getSnapshot().status))
      await hardwareLockStore.reconcile(token)
    return guardNavigation(() => {
      const dirty = dirtyGuardRef.current?.()
      return dirty ? { reason: dirty.reason } : null
    }, () => {
      const { key, view, spectrumFileGroup, spectrumRecordId } = target
      window.sessionStorage.setItem(refreshTargetKey, JSON.stringify({ userId: user.id, key, view, spectrumFileGroup, spectrumRecordId }))
      window.location.reload()
    })
  }

  useLayoutEffect(() => {
    window.sessionStorage.removeItem(refreshTargetKey)
  }, [])
  useLayoutEffect(() => {
    // A WebView reload or renewed login can outlive the UI that started the
    // operation. Restore only that device's controls from the initial dashboard.
    if (!loading && returningEntry && !dirtyGuardRef.current?.()) {
      const { page, view, key } = returningEntry
      setTarget({ page, key, view, entryView: view, explicitView: true, navigationId: 1 })
      setRefreshTarget(null)
      return
    }
    if (loading || !capabilities.length || !refreshTarget) return
    const entry = entries.find(item => item.key === refreshTarget.key)
    if (entry && !navigationAvailability(entry, currentMethod).disabled) {
      setTarget({ ...refreshTarget, page: entry.page, entryView: refreshTarget.view, explicitView: true, navigationId: 0 })
    }
    setRefreshTarget(null)
  }, [loading, capabilities, refreshTarget, entries, currentMethod, returningEntry])

  useLayoutEffect(() => {
    const session = { token, userId: user.id, canRead: canReadDevices }
    void deviceStatusStore.startSession(session, false)
    void hardwareLockStore.startSession(session)
    return () => {
      hardwareLockStore.stopSession()
      deviceStatusStore.stopSession()
    }
  }, [token, user.id, canReadDevices])
  useLayoutEffect(() => {
    runtimeEventsStore.startSession({ token, userId: user.id, canRead: canReadEvents })
    return () => runtimeEventsStore.stopSession()
  }, [token, user.id, canReadEvents])
  useLayoutEffect(() => {
    shellLayoutStore.startSession(user.id)
    return () => shellLayoutStore.stopSession()
  }, [user.id])
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (!event.ctrlKey || event.altKey || event.metaKey) return
      if (event.shiftKey && event.key.toLowerCase() === 'f') {
        event.preventDefault()
        if (!event.repeat) shellLayoutStore.toggleFocusMode()
      } else if (canReadEvents && !event.shiftKey && event.key === '`') {
        event.preventDefault()
        if (!event.repeat) shellLayoutStore.setInformationExpanded(!shellLayoutStore.getSnapshot().view.informationExpanded)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [canReadEvents])
  useEffect(() => {
    void loadData()
    return () => workspaceLoad.current?.abort()
  }, [loadData, user.id])
  useEffect(() => {
    setMethodDialogToken(null)
  }, [token, canWriteMethods])
  useEffect(() => {
    const root = document.documentElement
    themeStore.setSettingsTheme(settings?.display.theme ?? null)
    root.dataset.density = settings?.display.density === 'compact' ? 'compact' : 'comfortable'
    root.dataset.timezone = settings?.time.timezone || 'Asia/Shanghai'
  }, [settings])
  useEffect(() => {
    if (!toast) return
    const timeout = window.setTimeout(() => setToast(null), 2800)
    return () => window.clearTimeout(timeout)
  }, [toast])

  const handleNavigation = async (entry: NavigationEntry, spectrumFileGroup?: string, spectrumRecordId?: string,
    methodAction?: MethodShortcutAction, quickAccess = false) => {
    const sameTarget = entry.key === target.key && entry.view === target.view
      && spectrumFileGroup === target.spectrumFileGroup && spectrumRecordId === target.spectrumRecordId
    const createSample = quickAccess && entry.page === 'sample-acquisition' && user.permissions.includes('acquisition.write')
    if (sameTarget && !methodAction && !createSample) return true
    if (!canLeave()) return false
    const availability = navigationAvailability(entry, currentMethod)
    if (availability.disabled) {
      showToast(availability.reason ?? '当前入口不可用')
      return false
    }
    // MethodsPage owns the shared editor and protects actual method changes itself.
    const sameMethodPage = page === 'methods' && entry.page === 'methods'
    return guardNavigation(() => sameMethodPage ? null : dirtyGuardRef.current?.() ?? null, () => {
      const explicitView = entry.page === 'methods'
        ? Boolean(methodAction || quickAccess || entry.view === 'lines' || entry.view?.startsWith('print-') || page === 'methods')
        : entry.page === 'analysis' && Boolean(entry.view && entry.view !== 'raw')
      setMethodShortcut(methodAction ? { id: ++shortcutId.current, action: methodAction } : null)
      setTarget(current => ({
        page: entry.page, key: entry.key, view: entry.view, entryView: entry.view, explicitView,
        navigationId: current.navigationId + 1, spectrumFileGroup, spectrumRecordId, createSample
      }))
    })
  }
  const handleMethodShortcut = (action: MethodShortcutAction) => {
    if (!canWriteMethods) return
    const entry = entryForPage(entries, 'methods', 'conditions')
    if (entry) return handleNavigation(entry, undefined, undefined, action)
  }
  const handleSwitchMethod = () => {
    if (!canWriteMethods) return
    const blocked = switchBlockedReason()
    if (blocked) { showToast(blocked); return }
    if (page === 'methods') return handleMethodShortcut('open')
    else setMethodDialogToken(token)
  }
  const handleQuickNavigation = async (entry: NavigationEntry) => {
    const accepted = await handleNavigation(entry, undefined, undefined, undefined, true)
    if (accepted && entry.page === 'samples') setSampleEntryRequest(request => request + 1)
    return accepted
  }
  const handlePage = (nextPage: Page) => {
    const entry = entryForPage(entries, nextPage, nextPage === 'methods' ? 'conditions' : undefined)
    if (entry) return handleNavigation(entry)
  }
  const viewSpectrumFile = (group: string, recordId?: string) => {
    const entry = entryForPage(entries, 'spectra')
    if (entry) return handleNavigation(entry, group, recordId)
    else showToast('当前账号没有谱图查看权限')
  }
  const handleInternalView = useCallback((nextPage: Page, view: string) => {
    const entry = entryForPage(entries, nextPage, nextPage === 'analysis' ? undefined : view)
    if (!entry || !canLeave()) return
    setTarget(current => (current.page === nextPage || (current.page === 'mercury-calibration' && nextPage === 'acquisition'))
      && (current.view !== view || current.key !== entry.key) ? { ...current, page: nextPage, key: entry.key, view } : current)
  }, [canLeave, entries])
  const finishLogout = (passwordResetFor?: string) => {
    hardwareLockStore.stopSession()
    deviceStatusStore.stopSession()
    onLogout(passwordResetFor)
  }
  const handleLogout = () => {
    // A read-only account on the initial dashboard cannot stop another
    // operator's work. Keep the device held while an authorized user signs in.
    if (!loading && returningOwner && !returningEntry && !dirtyGuardRef.current?.()) {
      finishLogout()
      return
    }
    return guardNavigation(() => dirtyGuardRef.current?.() ?? null, finishLogout)
  }
  const handleMethodView = useCallback((view: string) => handleInternalView('methods', view), [handleInternalView])
  const handleAnalysisView = useCallback((view: string) => handleInternalView('analysis', view), [handleInternalView])

  return <>
    {health === 'offline' && (loading
      ? <StartupScreen />
      : <ErrorPage title="工作台加载失败" onRetry={() => void loadData(true)} />)}
    {workspaceLoaded && <div
      className={`app-shell${canReadEvents ? ' with-runtime-messages' : ''}`}
      style={{
        '--runtime-dock-height': `${canReadEvents ? dockHeight : 0}px`,
        display: health === 'offline' ? 'none' : undefined,
      } as CSSProperties}
      data-testid="app-shell"
      data-theme={theme}
      data-density={settings?.display.density ?? 'comfortable'}
      data-focus-mode={focusMode}
    >
      <RenderProfilerProbe id="WorkspaceApp" />
        <>
          <Sidebar
            version={about?.version}
            updateVersion={updates.enabled ? updates.offer?.version : undefined}
            onUpdate={updates.open}
            activeEntry={activeEntry}
            entries={entries}
            onNavigate={handleNavigation}
            currentMethod={currentMethod}
            showStatusBar={settings?.display.show_status_bar !== false}
            collapsed={sidebarCollapsed}
            focusMode={focusMode}
            onToggleCollapsed={shellLayoutStore.toggleSidebar}
            onToast={showToast}
          />
          <main className="main-area">
            <Header
              activeEntry={activeEntry}
              onRefresh={() => void handleRefresh()}
              loading={loading}
              onNavigate={handlePage}
              entries={entries}
              onNavigateEntry={handleQuickNavigation}
              onMethodShortcut={handleMethodShortcut}
              onSwitchMethod={handleSwitchMethod}
              user={user}
              currentMethod={currentMethod}
              theme={theme}
              onToggleTheme={themeStore.toggleTheme}
              focusMode={focusMode}
              onToggleFocusMode={shellLayoutStore.toggleFocusMode}
              onLogout={handleLogout}
              onRecoverTest={openDeviceRecovery}
            />
            {canWriteMethods && methodDialogToken === token && (
              <WorkspaceOpenMethodDialog token={token} selectedId={currentMethod?.method_id ?? null}
                switchBlockedReason={switchBlockedReason}
                beforeOpen={() => guardNavigation(() => {
                  const dirty = dirtyGuardRef.current?.()
                  return dirty ? { reason: dirty.reason } : null
                }, () => {})}
                onCancel={() => setMethodDialogToken(null)}
                onOpened={method => {
                  updateCurrentMethod(method)
                  setMethodDialogToken(null)
                  showToast('当前方法已打开')
                }} />
            )}
            <OpenDeviceRecoveryContext value={openDeviceRecovery}>
              <div className="page-scroll-region">
                {activeEntry && pageRegistration.shellHeading !== false && (
                  <PageHeading title={activeEntry.label} icon={iconForEntry(activeEntry)} actionsRef={setPageActionsTarget} />
                )}
                <ConfirmationContext value={confirm}>
                  <ScreenWidthContext.Provider value={settings?.display.screen_width_mm}>
                    {pageRegistration.render({
                      target, token, user, identity: workbenchIdentity, health, settings, about, updates, currentMethod, capabilities, entries,
                      actionsTarget: pageActionsTarget,
                      information: canReadEvents ? { expanded: informationExpanded, setExpanded: shellLayoutStore.setInformationExpanded } : undefined,
                      methodShortcut, sampleEntryRequest, onNavigate: handlePage, onNavigateEntry: handleNavigation,
                      onViewChange: handleInternalView, onMethodViewChange: handleMethodView, onAnalysisViewChange: handleAnalysisView,
                      onMethodShortcutHandled: () => setMethodShortcut(null), switchBlockedReason, registerDirtyGuard, guardNavigation,
                      onSpectroscopyLockChange: updateSpectroscopyLock, onSettingsChange: setSettings, onCurrentMethodChange: updateCurrentMethod,
                      onViewSpectra: viewSpectrumFile, onCurrentRunChange: rememberAnalysis, reportSource, onReportSourceChange: setReportSource,
                      onToast: showToast, onOwnPasswordReset: () => finishLogout(user.username)
                    })}
                  </ScreenWidthContext.Provider>
                </ConfirmationContext>
              </div>
            </OpenDeviceRecoveryContext>
            {canReadEvents && <MessagePanel key={user.id} userId={user.id} onHeightChange={setDockHeight}
              health={health} canReadDevices={canReadDevices} expanded={informationExpanded}
              onExpandedChange={shellLayoutStore.setInformationExpanded} />}
          </main>
        </>
      {updates.opened && updates.offer && <UpdateDialog offer={updates.offer} version={about?.version} token={token}
        canInstall={user.permissions.includes('maintenance.write')} close={updates.close}
        blocked={() => switchBlockedReason() ?? (dirtyGuardRef.current?.() ? '请先保存当前页面的修改，再安装更新。' : null)} />}
      {canReadDevices && !(page === 'acquisition' && target.view === 'device') && (
        <ConfirmationContext value={confirm}>
          <ConnectionTestRecovery token={token} request={recoveryRequest}
            canExecute={user.permissions.includes('devices.execute')} onToast={showToast} onLogout={handleLogout} />
        </ConfirmationContext>
      )}
      {confirmation && <ActionConfirmation options={confirmation} onAnswer={answer} />}
      {toast && (
        <div
          className={`toast ${toast.tone}`}
          role={toast.tone === 'error' ? 'alert' : 'status'}
          aria-live={toast.tone === 'error' ? 'assertive' : 'polite'}
        >
          {toast.tone === 'success' ? (
            <CheckCircle2 size={17} />
          ) : toast.tone === 'error' ? (
            <CircleX size={17} />
          ) : toast.tone === 'warning' ? (
            <AlertTriangle size={17} />
          ) : (
            <Info size={17} />
          )}
          <span>{toast.message}</span>
          <button title="关闭" onClick={() => setToast(null)}>
            <X size={14} />
          </button>
        </div>
      )}
    </div>}
  </>
}
