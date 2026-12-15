import { lazy, Suspense, useState, type ComponentType } from 'react'

/**
 * Share only successfully loaded views. A failed load stays local to its page
 * and retry creates a fresh lazy component without reloading other workbenches.
 */
export function pageOnDemand<Props extends object>(load: () => Promise<ComponentType<Props>>) {
  let ready: ComponentType<Props> | undefined

  return function DeferredPage(props: Props) {
    function createView(): ComponentType<Props> {
      if (ready) return ready
      return lazy(async () => {
        try {
          ready = await load()
          return { default: ready }
        } catch {
          return {
            default: () => (
              <section className="error-panel" role="alert">
                <h1>页面加载失败</h1>
                <button type="button" className="primary-button" onClick={() => setView(createView)}>重试</button>
              </section>
            ),
          }
        }
      })
    }

    const [View, setView] = useState<ComponentType<Props>>(createView)
    return <Suspense fallback={<div role="status">正在加载页面…</div>}><View {...props} /></Suspense>
  }
}
