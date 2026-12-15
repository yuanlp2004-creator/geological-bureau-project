import { useLayoutEffect, useRef, useState } from 'react'
import { AlertTriangle, X } from 'lucide-react'
import { DeviceStopRecovery } from '../pages/devices/DeviceStopRecovery'
import { useHardwareLock } from '../stores/hardwareLockStore'

// A test can fail before the task exists. Keep the underlying creation form mounted
// so that recovery can finish above it without discarding its inputs.
export function ConnectionTestRecovery({ token, canExecute, request, onLogout, onToast }: {
  token: string
  canExecute: boolean
  request: number
  onLogout: () => void
  onToast: (message: string) => void
}) {
  const { connectionTestRecovery, alignmentReleaseRecovery, operation } = useHardwareLock()
  const pending = connectionTestRecovery ?? alignmentReleaseRecovery
  const [dismissed, setDismissed] = useState<{ id: string; request: number }>()
  const dialog = useRef<HTMLDialogElement>(null)
  const visible = Boolean(pending && (dismissed?.id !== pending.id || dismissed.request !== request))
  useLayoutEffect(() => {
    const current = dialog.current
    if (!visible || !current) return
    current.showModal()
    return () => current.close()
  }, [visible, pending?.id])

  if (!pending || !visible) return null
  const dismiss = () => { if (!operation) setDismissed({ id: pending.id, request }) }
  return <dialog ref={dialog} className="action-confirmation connection-test-recovery"
    aria-labelledby="connection-test-recovery-title" aria-describedby="connection-test-recovery-help"
    onKeyDown={event => { if (event.key === 'Escape') event.stopPropagation() }}
    onCancel={event => { event.preventDefault(); dismiss() }}>
    <header>
      <h2 id="connection-test-recovery-title"><AlertTriangle size={18} aria-hidden="true" />
        {alignmentReleaseRecovery ? '断开调试连接' : '连接测试停机处理'}</h2>
      <button type="button" className="icon-button" aria-label="暂时关闭停机处理" disabled={Boolean(operation)}
        onClick={dismiss}><X size={15} aria-hidden="true" /></button>
    </header>
    <DeviceStopRecovery token={token} active canExecute={canExecute} onToast={onToast} />
    <p id="connection-test-recovery-help">
      {alignmentReleaseRecovery ? '断开后可继续摄谱。' : '确认停机后可继续。'}稍后可从任务窗口或顶栏返回。
    </p>
    <footer>
      {!canExecute && <button type="button" className="secondary-button" disabled={Boolean(operation)}
        onClick={onLogout}>切换账号</button>}
      <button type="button" className="secondary-button" disabled={Boolean(operation)} onClick={dismiss}>稍后处理</button>
    </footer>
  </dialog>
}
