/** The desktop handshake is scoped to the current backend generation. */
export type DesktopBackendStatus = 'external' | 'starting' | 'recovering' | 'running' | 'blocked'

type DesktopRuntime = {
  api_base: string
  process_key: string
  generation?: string | null
  status?: Exclude<DesktopBackendStatus, 'blocked'>
  recovered?: boolean
}

type BlockedDesktopRuntime = { status: 'blocked'; generation?: string | null }
type RuntimeStatus = DesktopRuntime | BlockedDesktopRuntime | null
type LifecycleUpdate = { generation: string | null; status: DesktopBackendStatus; recovered: boolean }

declare global {
  interface Window {
    __TAURI__?: {
      core?: { invoke: <T>(command: string, args?: Record<string, unknown>) => Promise<T> }
      event?: { listen: <T = LifecycleUpdate>(event: string, handler: (event: { payload?: T }) => void) => Promise<() => void> }
    }
  }
}

let runtimePromise: Promise<RuntimeStatus> | undefined
let listening: Promise<unknown> | undefined
const listeners = new Set<() => void>()

export function subscribeDesktopRuntime(listener: () => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

export function desktopRuntimeStatus(): Promise<RuntimeStatus> {
  const invoke = window.__TAURI__?.core?.invoke
  if (!invoke) return Promise.resolve(null)
  const listen = window.__TAURI__?.event?.listen
  if (!listening) {
    listening = listen ? listen('backend-lifecycle', (event) => {
      const change = event?.payload
      if (change?.status === 'blocked') {
        runtimePromise = Promise.resolve(change as BlockedDesktopRuntime)
      } else if (change?.status === 'running' && runtimePromise) {
        // Readiness changes independently of the endpoint and key. Reuse the
        // in-flight or cached handshake when native still reports its generation.
        runtimePromise = runtimePromise.then(current =>
          current && current.status !== 'blocked' && current.generation === change.generation
            ? { ...current, status: 'running', recovered: change.recovered }
            : invoke<RuntimeStatus>('runtime_config'))
      } else {
        runtimePromise = undefined
      }
      for (const listener of listeners) listener()
    }) : Promise.resolve()
  }
  runtimePromise ??= listening.then(() => invoke<RuntimeStatus>('runtime_config'))
  return runtimePromise
}

export async function desktopRuntime(): Promise<DesktopRuntime | null> {
  const runtime = await desktopRuntimeStatus()
  if (runtime?.status === 'blocked') throw new Error('本地服务已中断')
  return runtime
}

export async function retryBackendStart(): Promise<void> {
  const invoke = window.__TAURI__?.core?.invoke
  if (invoke) await invoke('retry_backend_start')
}
