/** Shared HTTP transport, desktop retry and API error conversion. */
import { desktopRuntime } from '../platform/runtime'

// Open wire models accept extensions. Keep their named fields for Omit and 'in' narrowing.
export type DeclaredFields<T> = {
  [K in keyof T as string extends K ? never : number extends K ? never : K]: T[K]
}

export type ApiFieldIssue = { field: string; code?: string; message?: string }

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code?: string,
    readonly details?: unknown,
    readonly fieldIssues: readonly ApiFieldIssue[] = []
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

type ErrorDetail = { code?: string; message?: string; details?: unknown; errors?: unknown; field_errors?: unknown }

function readFieldIssues(detail: ErrorDetail | undefined): ApiFieldIssue[] {
  const details = detail?.details as { field?: unknown; validation_errors?: unknown; errors?: unknown } | undefined
  const issues = new Map<string, ApiFieldIssue>()
  for (const group of [details?.validation_errors, detail?.errors, details?.errors, detail?.field_errors, [details?.field]]) {
    if (!Array.isArray(group)) continue
    for (const value of group) {
      const issue = typeof value === 'string' ? { field: value } : value
      if (typeof issue?.field !== 'string' || !issue.field.trim() || issues.has(issue.field)) continue
      issues.set(issue.field, {
        field: issue.field,
        code: typeof issue.code === 'string' ? issue.code : undefined,
        message: typeof issue.message === 'string' ? issue.message : undefined,
      })
    }
  }
  return [...issues.values()]
}

type TransportInit = RequestInit & { timeoutMs?: number }
type Startup = { controller: AbortController; promise: Promise<Response>; waiters: number }
let backend: { ready: boolean; generation?: string | null; startup?: Startup } = { ready: false }
let retiredDesktopToken: string | null = null

export function retireDesktopSession(token: string | null): void {
  if (token) retiredDesktopToken = token
}

export function resetBackendReady() {
  backend.startup?.controller.abort()
  backend = { ready: false }
}

export async function ensureBackendReady(signal?: AbortSignal): Promise<void> {
  const runtime = await desktopRuntime()
  signal?.throwIfAborted()
  const state = currentBackend(runtime?.generation)
  if (!runtime || state.ready) return

  if (!state.startup) {
    const controller = new AbortController()
    state.startup = {
      controller,
      promise: sendRequest('/health', { signal: controller.signal, timeoutMs: 25_000 }, true),
      waiters: 0
    }
  }
  const startup = state.startup
  startup.waiters += 1
  let abort: (() => void) | undefined
  try {
    await new Promise<void>((resolve, reject) => {
      abort = () => reject(signal?.reason)
      signal?.addEventListener('abort', abort, { once: true })
      startup.promise.then(() => resolve(), reject)
    })
  } finally {
    if (abort) signal?.removeEventListener('abort', abort)
    startup.waiters -= 1
    if (startup.waiters === 0) {
      state.startup = undefined
      startup.controller.abort()
    }
  }
}

function waitForRetry(signal: AbortSignal, delay: number): Promise<void> {
  return new Promise((resolve) => {
    const done = () => {
      window.clearTimeout(timer)
      signal.removeEventListener('abort', done)
      resolve()
    }
    const timer = window.setTimeout(done, delay)
    signal.addEventListener('abort', done, { once: true })
  })
}

export async function retryInitialRead<T>(read: () => Promise<T>, signal: AbortSignal): Promise<T> {
  for (let attempt = 1; ; attempt++) {
    signal.throwIfAborted()
    try {
      return await read()
    } catch (error) {
      signal.throwIfAborted()
      if (attempt === 3 || (error instanceof ApiError && error.status > 0 && error.status < 500)) throw error
      await waitForRetry(signal, attempt * 250)
    }
  }
}

export function requestRaw(path: string, init?: TransportInit): Promise<Response> {
  return sendRequest(path, init)
}

function currentBackend(generation?: string | null) {
  if (backend.generation !== generation) {
    resetBackendReady()
    backend.generation = generation
  }
  return backend
}

export function outcomeUnknown() {
  return new ApiError('未能确认操作结果，请刷新查看当前状态后再决定是否重试', 0, 'request_outcome_unknown')
}

// A response may arrive one header or one NDJSON record at a time. Keep the
// original deadline and caller signal until consumption, cancellation or EOF.
function trackedBody(response: Response, signal: AbortSignal, readOnly: boolean, cleanup: () => void): Response {
  const reader = response.body!.getReader()
  let closed = false
  let abort: () => void
  const finish = () => {
    closed = true
    signal.removeEventListener('abort', abort)
    cleanup()
  }
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      abort = () => {
        finish()
        controller.error(readOnly ? signal.reason : outcomeUnknown())
        void reader.cancel(signal.reason).catch(() => {})
      }
      signal.addEventListener('abort', abort, { once: true })
      if (signal.aborted) abort()
    },
    async pull(controller) {
      try {
        const { done, value } = await reader.read()
        if (closed) return
        if (!done) return controller.enqueue(value)
        finish()
        controller.close()
      } catch (error) {
        if (closed) return
        finish()
        controller.error(readOnly ? error : outcomeUnknown())
      }
    },
    cancel(reason) {
      finish()
      return reader.cancel(reason)
    }
  })
  return new Response(body, { status: response.status, statusText: response.statusText, headers: response.headers })
}

async function sendRequest(path: string, init?: TransportInit, waitForStartup = false): Promise<Response> {
  const runtime = await desktopRuntime()
  const state = currentBackend(runtime?.generation)
  if (runtime && retiredDesktopToken && new Headers(init?.headers).get('Authorization') === `Bearer ${retiredDesktopToken}`) {
    throw new ApiError('本地服务已恢复，请重新登录', 401, 'backend_session_retired')
  }
  const readOnly = ['GET', 'HEAD'].includes((init?.method ?? 'GET').toUpperCase())
  if (!readOnly && (runtime?.status === 'starting' || runtime?.status === 'recovering')) {
    throw new ApiError('本地服务正在连接，请稍后重新发起操作', 0, 'backend_starting')
  }
  const localBackend = runtime && path.startsWith('/')
  const endpoint = localBackend ? `${runtime.api_base}${path}` : path
  const { timeoutMs = 8000, ...fetchInit } = init ?? {}
  const requestInit = {
    ...fetchInit,
    // The sidecar changes port on restart. Its live responses must neither
    // open old WebView2 HTTP cache entries nor create new ones.
    cache: 'no-store' as const,
    headers: {
      'Content-Type': 'application/json',
      ...(runtime ? { 'X-GeoSpectrum-Process-Key': runtime.process_key } : {}),
      ...(init?.headers ?? {})
    }
  }
  let response: Response
  // Only safe reads may wait for sidecar startup. A lost response must never
  // cause a command that may already have committed to be sent again.
  const controller = new AbortController()
  const abort = () => controller.abort(init?.signal?.reason)
  init?.signal?.addEventListener('abort', abort, { once: true })
  if (init?.signal?.aborted) abort()
  const timeout = window.setTimeout(() => controller.abort(new DOMException('请求超时', 'TimeoutError')), timeoutMs)
  const cleanup = () => {
    window.clearTimeout(timeout)
    init?.signal?.removeEventListener('abort', abort)
  }
  let trackingBody = false
  try {
    for (;;) {
      controller.signal.throwIfAborted()
      try {
        response = await fetch(endpoint, { ...requestInit, signal: controller.signal })
        controller.signal.throwIfAborted()
        if (localBackend) state.ready = true
        break
      } catch (error) {
        if (!readOnly) throw outcomeUnknown()
        if (controller.signal.aborted) throw controller.signal.reason
        if (!waitForStartup || state.ready) throw error
        await waitForRetry(controller.signal, 100)
      }
    }
    // Chromium can expose an empty stream on 204. Fetch forbids constructing
    // a new Response with a stream for any bodyless status.
    const noBody = init?.method?.toUpperCase() === 'HEAD' || [204, 205, 304].includes(response.status)
    if (response.body && !noBody) {
      if (waitForStartup && response.ok) {
        // The shared health probe uses only the HTTP status.
        void response.body.cancel().catch(() => {})
      } else {
        response = trackedBody(response, controller.signal, readOnly, cleanup)
        trackingBody = true
      }
    }
  } finally {
    if (!trackingBody) cleanup()
  }
  if (!response.ok) {
    const body = await response.text()
    try {
      const parsed = JSON.parse(body) as { detail?: string | ErrorDetail | unknown[] }
      const detail = parsed.detail
      const structured = !Array.isArray(detail) && typeof detail === 'object' && detail ? detail : undefined
      const message = typeof detail === 'string' ? detail : structured?.message
      const code = structured?.code
      throw new ApiError(
        message || (response.status === 422 ? '输入数据无效' : body || `${response.status} ${response.statusText}`),
        response.status,
        code,
        structured?.details,
        readFieldIssues(structured)
      )
    } catch (error) {
      if (error instanceof SyntaxError)
        throw new ApiError(body || `${response.status} ${response.statusText}`, response.status)
      throw error
    }
  }
  return response
}

export async function request<T>(path: string, init?: TransportInit): Promise<T> {
  const response = await requestRaw(path, init)
  if (response.status === 204 || response.status === 205 || init?.method?.toUpperCase() === 'HEAD') {
    return undefined as T
  }
  try {
    return await response.json() as T
  } catch (error) {
    if (!['GET', 'HEAD'].includes((init?.method ?? 'GET').toUpperCase())) throw outcomeUnknown()
    throw error
  }
}
