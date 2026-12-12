import { LayoutDashboard, RefreshCw } from 'lucide-react'
import { AppIcon } from '../components/AppIcon'

function DisabledPage({ item }: { item: { label: string; icon: typeof LayoutDashboard; hint: string } }) {
  const Icon = item.icon
  return (
    <div className="page-content disabled-page">
      <div className="disabled-illustration">
        <Icon size={34} />
      </div>
      <span className="section-kicker">MODULE NOT ENABLED</span>
      <h1>{item.label}</h1>
      <p>{item.hint}。当前步骤只提供导航入口，业务数据和操作会在对应阶段交付。</p>
      <div className="disabled-track">
        <span className="track-done" />
        <span />
        <span />
        <span />
      </div>
    </div>
  )
}

export function StartupScreen({ recovering = false }: { recovering?: boolean }) {
  return (
    <main className="auth-shell">
      <div className="auth-panel">
        <AppIcon size={48} />
        <strong>GeoSpectrum</strong>
        <span role="status">{recovering ? '正在恢复软件…' : '正在启动软件…'}</span>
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
