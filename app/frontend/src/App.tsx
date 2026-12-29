import { useCallback, useEffect, useRef, useState } from 'react'
import { api, ApiError, type AuthUser, type CurrentMethodState } from './api'
import { ensureBackendReady, resetBackendReady, retireDesktopSession, retryInitialRead } from './api/client'
import { AuthForm } from './pages/auth/AuthForm'
import { ErrorPage, StartupScreen } from './layout/StatusPages'
import { WorkspaceApp } from './layout/WorkspaceApp'
import { retryBackendStart, desktopRuntimeStatus, subscribeDesktopRuntime, type DesktopBackendStatus } from './platform/runtime'
import { themeStore } from './stores/themeStore'
import { workbenchStore } from './stores/workbenchStore'

const desktopTicketKey = 'geospectrum.desktop-ticket'

function forgetDesktopTicket() {
  if (window.__TAURI__) window.localStorage.removeItem(desktopTicketKey)
}

const methodIdentity = (method: CurrentMethodState) => JSON.stringify([
  method.method_id, method.version, method.action_state, method.referenced_version?.content_sha256,
])

function sameRecoveryAccount(before: AuthUser, after: AuthUser) {
  return before.id === after.id && before.username === after.username
    && JSON.stringify([...before.roles].sort()) === JSON.stringify([...after.roles].sort())
    && JSON.stringify([...before.permissions].sort()) === JSON.stringify([...after.permissions].sort())
}

function App() {
  const [mode, setMode] = useState<'loading' | 'waiting-data' | 'startup-error' | 'bootstrap' | 'login' | 'authenticated'>('loading')
  const [resetUsername, setResetUsername] = useState('')
  const [token, setToken] = useState<string | null>(null)
  const [user, setUser] = useState<AuthUser | null>(null)
  const [authError, setAuthError] = useState<Error | string | null>(null)
  const [backendStatus, setBackendStatus] = useState<DesktopBackendStatus | undefined>()
  const [recoveryError, setRecoveryError] = useState<string | null>(null)
  const [requestingRecovery, setRequestingRecovery] = useState(false)
  const [recoveryNotice, setRecoveryNotice] = useState(false)
  const [checkingRecovery, setCheckingRecovery] = useState(false)
  const [retainWorkspace, setRetainWorkspace] = useState(false)
  const [workspaceRevision, setWorkspaceRevision] = useState(0)
  const connectedGeneration = useRef<string | null>(null)
  const authAttempt = useRef<AbortController | null>(null)
  const currentAccount = useRef<AuthUser | null>(null)
  const currentMethod = useRef<string | null>(null)
  const retainedWorkspace = useRef<{ user: AuthUser; method: string | null } | null>(null)
  const blockedWorkspace = useRef(false)
  currentAccount.current = mode === 'authenticated' ? user : null
  const rememberMethod = useCallback((method: CurrentMethodState | null) => {
    currentMethod.current = method ? methodIdentity(method) : null
  }, [])

  const showAuthScreen = useCallback((nextMode: 'loading' | 'bootstrap' | 'login') => {
    themeStore.deactivate()
    setAuthError(null)
    setResetUsername('')
    setMode(nextMode)
  }, [])

  const activateSession = useCallback(async (accessToken: string, account: AuthUser, signal: AbortSignal) => {
    if (signal.aborted) return
    const previous = retainedWorkspace.current
    if (previous) {
      let restore = sameRecoveryAccount(previous.user, account)
      if (restore && account.permissions.includes('methods.read')) {
        restore = previous.method !== null && await api.currentMethod(accessToken)
          .then(method => methodIdentity(method) === previous.method, () => false)
      }
      if (signal.aborted) return
      if (!restore) {
        workbenchStore.clearAll()
        setWorkspaceRevision(value => value + 1)
      }
      retainedWorkspace.current = null
      setRetainWorkspace(false)
    }
    window.sessionStorage.setItem('geospectrum.token', accessToken)
    themeStore.activateUser(account.id)
    setToken(accessToken)
    setUser(account)
    setMode('authenticated')
  }, [])

  const startAuth = useCallback(async (recovering = false) => {
    if (recovering) window.sessionStorage.removeItem('geospectrum.token')
    authAttempt.current?.abort()
    const controller = new AbortController()
    authAttempt.current = controller
    const { signal } = controller
    showAuthScreen('loading')
    setCheckingRecovery(recovering)
    try {
      await ensureBackendReady(signal)
      if (signal.aborted) return
      const status = await retryInitialRead(() => api.authStatus(signal), signal)
      if (signal.aborted) return
      if (!status.bootstrapped) {
        forgetDesktopTicket()
        window.sessionStorage.removeItem('geospectrum.token')
        showAuthScreen('bootstrap')
        return
      }
      const savedToken = window.sessionStorage.getItem('geospectrum.token')
      if (savedToken) {
        try {
          const savedUser = await retryInitialRead(() => api.me(savedToken, signal), signal)
          await activateSession(savedToken, savedUser, signal)
          return
        } catch (error) {
          if (signal.aborted) return
          if (!(error instanceof ApiError) || error.status !== 401) throw error
          window.sessionStorage.removeItem('geospectrum.token')
        }
      }
      const ticket = window.__TAURI__ && window.localStorage.getItem(desktopTicketKey)
      if (ticket) {
        try {
          // Resume creates a session. Never replay this POST on a transport failure.
          const result = await api.resumeDesktop(ticket, signal)
          await activateSession(result.access_token, result.user, signal)
          return
        } catch (error) {
          if (signal.aborted) return
          if (!(error instanceof ApiError) || ![401, 422].includes(error.status)) throw error
          forgetDesktopTicket()
        }
      }
      showAuthScreen('login')
    } catch {
      if (signal.aborted) return
      // Copying and checking a large database can outlast the initial health probe.
      const runtime = await desktopRuntimeStatus().catch(() => null)
      if (!signal.aborted) setMode(runtime?.status === 'starting' ? 'waiting-data' : 'startup-error')
    } finally {
      if (authAttempt.current === controller) {
        authAttempt.current = null
        setCheckingRecovery(false)
      }
    }
  }, [activateSession, showAuthScreen])

  useEffect(() => {
    void startAuth()
    return () => authAttempt.current?.abort()
  }, [startAuth])

  useEffect(() => {
    if (mode === 'waiting-data' && backendStatus === 'running') void startAuth()
  }, [backendStatus, mode, startAuth])

  useEffect(() => {
    if (!window.__TAURI__?.core?.invoke) return
    let disposed = false
    let revision = 0
    let interrupted = false
    const observe = async () => {
      const current = ++revision
      try {
        const runtime = await desktopRuntimeStatus()
        if (disposed || current !== revision || !runtime) return
        setBackendStatus(runtime.status)
        const replaced = runtime.status === 'running' && runtime.recovered
          && (connectedGeneration.current !== null || interrupted)
          && runtime.generation !== connectedGeneration.current
        interrupted = runtime.status === 'blocked' || runtime.status === 'recovering'
        if ((runtime.status === 'recovering' || replaced) && currentAccount.current
          && !blockedWorkspace.current && !retainedWorkspace.current) {
          retainedWorkspace.current = { user: currentAccount.current, method: currentMethod.current }
          setRetainWorkspace(true)
        }
        if (runtime.status === 'blocked' || runtime.status === 'recovering' || replaced) {
          const oldToken = window.sessionStorage.getItem('geospectrum.token')
          retireDesktopSession(oldToken)
          window.sessionStorage.removeItem('geospectrum.token')
        }
        if (runtime.status === 'blocked' || runtime.status === 'recovering') {
          if (runtime.status === 'blocked') {
            blockedWorkspace.current = true
            retainedWorkspace.current = null
            setRetainWorkspace(false)
          }
          authAttempt.current?.abort()
        } else if (runtime.status === 'running' && runtime.generation) {
          if (replaced) {
            resetBackendReady()
            if (connectedGeneration.current !== null) setRecoveryNotice(true)
            void startAuth(true)
            blockedWorkspace.current = false
          }
          connectedGeneration.current = runtime.generation
        }
      } catch {
        if (!disposed && current === revision) setBackendStatus('blocked')
      }
    }
    const unsubscribe = subscribeDesktopRuntime(() => { void observe() })
    void observe()
    return () => { disposed = true; unsubscribe() }
  }, [startAuth])

  const recover = async () => {
    setRecoveryError(null)
    setRequestingRecovery(true)
    try {
      await retryBackendStart()
    } catch (error) {
      setRecoveryError(String(error))
    } finally {
      setRequestingRecovery(false)
    }
  }

  const retryConnection = () => {
    resetBackendReady()
    void startAuth()
  }

  const handleLogin = async (username: string, password: string) => {
    setResetUsername('')
    authAttempt.current?.abort()
    const controller = new AbortController()
    authAttempt.current = controller
    const { signal } = controller
    setAuthError(null)
    try {
      forgetDesktopTicket()
      const result = await api.login(username, password, signal)
      if (signal.aborted) return
      if (window.__TAURI__ && result.desktop_ticket) {
        window.localStorage.setItem(desktopTicketKey, result.desktop_ticket)
      }
      await activateSession(result.access_token, result.user, signal)
    } catch (error) {
      if (signal.aborted) return
      setAuthError(
        error instanceof ApiError && error.code === 'auth_invalid_credentials'
          ? '用户名或密码错误'
          : error instanceof Error ? error : '登录失败，请稍后重试'
      )
    } finally {
      if (authAttempt.current === controller) authAttempt.current = null
    }
  }

  const handleRegistration = async (username: string, password: string) => {
    authAttempt.current?.abort()
    const controller = new AbortController()
    authAttempt.current = controller
    setAuthError(null)
    try {
      await api.bootstrap(username, password)
      if (controller.signal.aborted) return
      showAuthScreen('login')
    } catch (error) {
      if (!controller.signal.aborted) setAuthError(error instanceof Error ? error : '注册管理员失败')
    } finally {
      if (authAttempt.current === controller) authAttempt.current = null
    }
  }

  const handleLogout = async (passwordResetFor?: string) => {
    authAttempt.current?.abort()
    forgetDesktopTicket()
    window.sessionStorage.removeItem('geospectrum.token')
    currentAccount.current = null
    retainedWorkspace.current = null
    setRetainWorkspace(false)
    setRecoveryNotice(false)
    workbenchStore.clearAll()
    setToken(null)
    setUser(null)
    showAuthScreen('login')
    if (passwordResetFor) setResetUsername(passwordResetFor)
    else if (token) await api.logout(token).catch(() => undefined)
  }

  if (backendStatus === 'blocked')
    return <ErrorPage title={connectedGeneration.current ? '本机服务已中断' : '本机服务启动失败'}
      detail={recoveryError} busy={requestingRecovery} onRetry={() => void recover()} />
  const recovering = backendStatus === 'recovering' || checkingRecovery
  const showWorkspace = mode === 'authenticated' && !recovering
  return <>
    {token && user && (mode === 'authenticated' || retainWorkspace) &&
      <div key="workspace" hidden={!showWorkspace} inert={!showWorkspace}>
        <WorkspaceApp key={`${user.id}:${workspaceRevision}`} token={token} user={user}
          onCurrentMethodObserved={rememberMethod} onLogout={handleLogout} />
      </div>}
    {(mode === 'loading' || mode === 'waiting-data' || recovering) &&
      <StartupScreen recovering={recovering && connectedGeneration.current !== null} waitingData={mode === 'waiting-data'} />}
    {!recovering && mode === 'startup-error' && <ErrorPage title="本机服务启动失败" onRetry={retryConnection} />}
    {!recovering && (mode === 'bootstrap' || mode === 'login') &&
      <AuthForm key={mode} mode={mode} error={authError} onSubmit={mode === 'login' ? handleLogin : handleRegistration}
        initialUsername={resetUsername}
        notice={mode === 'login' && recoveryNotice ? '本地服务已恢复，请重新登录。' : undefined} />}
    {recoveryNotice && showWorkspace && <div className="backend-recovery-notice" role="status">
      <span>本地服务已恢复</span>
      <button className="secondary-button" type="button" onClick={() => setRecoveryNotice(false)}>关闭</button>
    </div>}
  </>
}

export default App
