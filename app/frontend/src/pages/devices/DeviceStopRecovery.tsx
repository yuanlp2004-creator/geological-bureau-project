import { useEffect, useState } from 'react'
import { api, type DeviceDiagnostics } from '../../api'
import { useConfirmation } from '../../components/ActionConfirmation'
import { acquireHardwareOperation, hardwareLockStore, useHardwareLock, useHardwareOwner } from '../../stores/hardwareLockStore'

const owner = 'device-connection'

export function DeviceStopRecovery({ token, active, canExecute, onToast }: {
  token: string; active: boolean; canExecute: boolean; onToast: (message: string) => void
}) {
  useHardwareOwner(token, owner, active)
  const confirm = useConfirmation()
  const { operation, status } = useHardwareLock()
  const [adapter, setAdapter] = useState<DeviceDiagnostics['adapter'] | null>(null)

  useEffect(() => {
    if (!active || operation) return
    let current = true
    void hardwareLockStore.reconcile(token).then(result => {
      if (current && result) setAdapter(result.adapter)
    })
    return () => { current = false }
  }, [active, operation, status, token])

  const test = adapter?.connection_test_recovery
  if (!test && status !== 'stop_unconfirmed') return null

  const disconnect = async (confirmedTestId?: string) => {
    const command = acquireHardwareOperation({ owner, kind: 'disconnect' }, onToast)
    if (!command) return
    try {
      const result = await api.disconnectDevice(token, confirmedTestId)
      if (result.diagnostics.connected || result.diagnostics.turning)
        throw new Error('设备断开结果尚未确认')
      if (!hardwareLockStore.completeOperation(command, { adapter: result.diagnostics })) return
      setAdapter(result.diagnostics)
      onToast(confirmedTestId ? '可以重新连接设备' : '设备已停止')
    } catch (error) {
      hardwareLockStore.failOperation(command, error)
      void confirm({ title: '停机未确认', message: error instanceof Error ? error.message : '请检查仪器状态',
        confirmLabel: '确定', cancelLabel: null })
    }
  }

  return <div className="device-stop-recovery" aria-label="停机处理">
    <p className="field-hint">停止未收到回执，请检查仪器状态。</p>
    <div className="connection-actions">
      <button type="button" className="secondary-button" disabled={!canExecute || Boolean(operation)}
        onClick={() => void disconnect()}>重试停止</button>
      {test && <button type="button" className="secondary-button" disabled={!canExecute || Boolean(operation)}
        onClick={() => void disconnect(test.id)}>仪器已停，解除重连限制</button>}
    </div>
  </div>
}
