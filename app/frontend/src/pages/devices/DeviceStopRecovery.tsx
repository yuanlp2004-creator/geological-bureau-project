import { api } from '../../api'
import { useConfirmation } from '../../components/ActionConfirmation'
import { acquireHardwareOperation, hardwareLockStore, useHardwareLock, useHardwareOwner } from '../../stores/hardwareLockStore'

const owner = 'device-connection'

export function DeviceStopRecovery({ token, active, canExecute, onToast }: {
  token: string; active: boolean; canExecute: boolean; onToast: (message: string) => void
}) {
  useHardwareOwner(token, owner, active)
  const confirm = useConfirmation()
  const { operation, connectionTestRecovery: test, alignmentReleaseRecovery: release } = useHardwareLock()
  if (!active) return null

  if (release) {
    const disconnect = async () => {
      if (!canExecute || hardwareLockStore.getSnapshot().alignmentReleaseRecovery?.id !== release.id) return
      const command = acquireHardwareOperation({ owner, kind: 'disconnect' }, onToast)
      if (!command) return
      try {
        const { diagnostics } = await api.retryAlignmentRelease(token, release.id)
        if (diagnostics.connected || diagnostics.turning || diagnostics.alignment_release_recovery ||
            diagnostics.last_alignment_release_id !== release.id)
          throw new Error('尚未确认原调试连接已断开')
        if (hardwareLockStore.completeOperation(command, { adapter: diagnostics }))
          onToast('调试连接已断开，可以继续摄谱')
      } catch (error) {
        hardwareLockStore.failOperation(command, error)
        void confirm({ title: '断开失败', message: error instanceof Error ? error.message : '请检查设备连接',
          confirmLabel: '确定', cancelLabel: null })
      }
    }
    return <div className="device-stop-recovery" aria-label="停机处理">
      <p className="field-hint">{release.port ? `${release.port} ` : ''}原调试连接未能断开，本次摄谱尚未开始。</p>
      {canExecute ? <div className="connection-actions">
        <button type="button" className="primary-button" disabled={Boolean(operation)}
          onClick={() => void disconnect()}>重试断开</button>
      </div> : <p className="field-hint">请切换到有设备操作权限的账号重试断开。</p>}
    </div>
  }

  if (!test) return null
  const canRetry = canExecute || test.can_retry === true

  const stop = async (operatorConfirmed: boolean) => {
    if (operatorConfirmed ? !canExecute : !canRetry) return
    if (hardwareLockStore.getSnapshot().connectionTestRecovery?.id !== test.id) return
    const command = acquireHardwareOperation({ owner, kind: 'disconnect' }, onToast)
    if (!command) return
    try {
      const result = operatorConfirmed
        ? await api.disconnectDevice(token, test.id)
        : await api.retryDeviceConnectionTestStop(token, test.id)
      const receipt = result.diagnostics.last_connection_test_stop
      const confirmed = operatorConfirmed ? receipt?.stop_confirmed_by === 'operator'
        : receipt?.stop_confirmed_by === 'instrument' || receipt?.stop_confirmed_by === 'port_closed'
      if (result.diagnostics.connected || result.diagnostics.turning || result.diagnostics.connection_test_recovery
        || receipt?.id !== test.id || !confirmed)
        throw new Error('本次连接测试的停机结果尚未确认')
      if (!hardwareLockStore.completeOperation(command, { adapter: result.diagnostics })) return
      onToast(operatorConfirmed ? '可以重新连接设备' : '连接测试已停止')
    } catch (error) {
      hardwareLockStore.failOperation(command, error)
      void confirm({ title: '停机未确认', message: error instanceof Error ? error.message : '请检查仪器状态',
        confirmLabel: '确定', cancelLabel: null })
    }
  }

  return <div className="device-stop-recovery" aria-label="停机处理">
    <p className="field-hint">{test.port ? `${test.port} ` : ''}连接测试停机未确认，请检查仪器状态。</p>
    {canRetry ? <div className="connection-actions">
      <button type="button" className="primary-button" disabled={Boolean(operation)}
        onClick={() => void stop(false)}>重试停止</button>
      {canExecute && <button type="button" className="secondary-button" disabled={Boolean(operation)}
        onClick={() => void stop(true)}>仪器已停，解除重连限制</button>}
    </div> : <p className="field-hint">请由发起本次测试的操作员或设备管理员处理。</p>}
  </div>
}
