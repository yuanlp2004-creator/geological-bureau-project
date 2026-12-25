import { RefreshCw } from 'lucide-react'
import { AppIcon } from '../components/AppIcon'

export function StartupScreen({ recovering = false, waitingData = false }: { recovering?: boolean; waitingData?: boolean }) {
  return (
    <main className="auth-shell">
      <div className="auth-panel">
        <AppIcon size={48} />
        <strong>GeoSpectrum</strong>
        <span role="status">{recovering ? '正在恢复软件…' : waitingData ? '正在准备本地数据，请稍候…' : '正在启动软件…'}</span>
      </div>
    </main>
  )
}

export function ErrorPage({ title, detail, busy = false, onRetry }: {
  title: string
  detail?: string | null
  busy?: boolean
  onRetry: () => void
}) {
  return (
    <main className="auth-shell">
      <div className="auth-panel">
        <AppIcon size={48} />
        <strong role="alert">{title}</strong>
        {detail && <p className="auth-error" role="alert">{detail}</p>}
        <button className="primary-button" type="button" disabled={busy} onClick={onRetry}>
          <RefreshCw size={16} aria-hidden="true" />
          {busy ? '正在重试…' : '重试'}
        </button>
      </div>
    </main>
  )
}
