import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ArrowUpCircle, CheckCircle2, Download, RefreshCw, X } from 'lucide-react'
import { discard, finish, stage, type Progress, type UpdateOffer, type Updates } from '../platform/updates'
import './software-update.css'

export function UpdateSettings({ updates }: { updates: Updates }) {
  if (!updates.desktop) return null
  return <div className="update-settings">
    <div>
      <button type="button" role="switch" aria-checked={updates.enabled} onClick={updates.toggle}>
        更新推送<span className="update-switch" aria-hidden="true" />
      </button>
      <button type="button" className="secondary-button" onClick={updates.check} disabled={updates.checking}>
        <RefreshCw size={14} aria-hidden="true" />{updates.checking ? '正在检查' : '检查更新'}
      </button>
    </div>
    <p>{updates.enabled ? '发现新版本时，在侧边栏显示更新按钮。' : '已关闭自动检查，仍可手动检查更新。'}</p>
    <div role="status">{updates.storageError || updates.message}</div>
  </div>
}

function megabytes(bytes: number) { return (bytes / 1048576).toFixed(1) }

export function UpdateDialog({ offer, version, token, canInstall, blocked, close }: {
  offer: UpdateOffer; version?: string; token: string; canInstall: boolean
  blocked: () => string | null; close: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const staged = useRef<string | null>(null)
  const [phase, setPhase] = useState<'available' | 'downloading' | 'ready' | 'finishing' | 'saved'>('available')
  const [progress, setProgress] = useState<Progress>([0, null])
  const [error, setError] = useState('')
  const [path, setPath] = useState('')
  const saving = phase === 'finishing'
  const downloading = phase === 'downloading'
  const ready = phase === 'ready'
  const [received, total] = progress

  useLayoutEffect(() => {
    const node = dialog.current!
    node.showModal()
    return () => {
      node.close()
      if (staged.current) void discard(staged.current)
    }
  }, [])

  useEffect(() => {
    const listening = window.__TAURI__?.event?.listen<Progress>('update-progress', event => {
      if (event.payload) setProgress(event.payload)
    })
    return () => { void listening?.then(unlisten => unlisten()) }
  }, [])

  async function download() {
    setError('')
    setProgress([0, null])
    setPhase('downloading')
    try {
      staged.current = crypto.randomUUID()
      await stage(offer.version, staged.current)
      if (!dialog.current?.open) return
      setPhase('ready')
    } catch (reason) {
      staged.current = null
      setError(String(reason))
      setPhase('available')
    }
  }

  async function apply() {
    if (!staged.current) return
    const reason = offer.installed && blocked()
    if (reason) { setError(reason); return }
    setError('')
    setPhase('finishing')
    try {
      const location = await finish(staged.current, offer.installed, token)
      setPath(location)
      setPhase('saved')
    } catch (reason) {
      setError(String(reason))
      setPhase('available')
    } finally {
      staged.current = null
    }
  }

  return <dialog ref={dialog} className="action-confirmation software-update" aria-labelledby="update-title"
    onKeyDown={event => event.stopPropagation()}
    onCancel={event => { event.preventDefault(); if (!saving) close() }}>
    <header>
      <h2 id="update-title"><ArrowUpCircle size={21} aria-hidden="true" />{path ? '安装包已保存' : '发现新版本'}</h2>
      <button type="button" className="icon-button" aria-label="关闭更新" disabled={saving} onClick={close}><X size={16} /></button>
    </header>
    <div className="update-version">GeoSpectrum {version && <>v{version} → </>}<strong>v{offer.version}</strong></div>
    {path ? <p>请先保存工作并退出软件，再运行安装包。<br />{path}</p> : <>
      {offer.notes && <p className="update-notes">{offer.notes}</p>}
      <p>{!canInstall ? '请联系有维护权限的管理员更新软件。' : offer.installed
        ? '安装时将退出并重启软件。请先保存工作，结束摄谱并断开设备。'
        : '当前为便携版。校验通过后可将安装包保存到下载目录，原程序会保留。'}</p>
      {downloading && <div className="update-progress">
        <progress value={total ? received : undefined} max={total || 1} aria-label="下载进度" />
        {total && received === total ? '正在校验签名…' :
          `已下载 ${megabytes(received)}${total ? ' / ' + megabytes(total) : ''} MB`}
      </div>}
      {ready && <div className="update-verified"><CheckCircle2 size={15} />签名和版本校验通过</div>}
      {error && <p role="alert">{error}</p>}
    </>}
    <footer>
      <button type="button" className="secondary-button" onClick={close} disabled={saving}>
        {path || !canInstall ? '关闭' : downloading ? '取消下载' : '稍后再说'}
      </button>
      {canInstall && !path && <button type="button" className="primary-button" disabled={saving || downloading}
        onClick={ready ? apply : download}>
        {saving ? (offer.installed ? '正在准备安装…' : '正在保存…') :
          ready ? (offer.installed ? '退出并安装' : '保存安装包') :
          downloading ? '正在下载…' : <><Download size={15} aria-hidden="true" />下载更新</>}
      </button>}
    </footer>
  </dialog>
}
