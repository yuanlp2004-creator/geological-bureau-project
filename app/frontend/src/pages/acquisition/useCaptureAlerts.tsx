import { useEffect, useRef, useState } from 'react'
import { ApiError } from '../../api/client'
import { ActionConfirmation } from '../../components/ActionConfirmation'
import { useHardwareLock } from '../../stores/hardwareLockStore'
import { isAcquisitionTask, type CaptureTask } from './captureWorkflow'

type Issue = { title: string; message: string; confirmLabel: string }

const stopIssue: Issue = {
  title: '仪器停止未确认',
  message: '请检查仪器状态，返回后点击“停止摄谱”重试。确认停机前无法继续采集。',
  confirmLabel: '返回处理',
}

// Raise a dialog only for a live operation or an outstanding hardware action.
// Reading a historical failure must never replay the dialog.
export function useCaptureAlerts(active: boolean, owner: string, selected: CaptureTask | null) {
  const hardware = useHardwareLock()
  const pendingStop = hardware.status === 'stop_unconfirmed' && hardware.activeOwner === owner
  const [issue, setIssue] = useState<Issue | null>(null)
  const last = useRef('')
  const intervention = selected && isAcquisitionTask(selected) && selected.monitoring?.state.awaiting_intervention
    ? selected.monitoring.state : undefined
  const show = (key: string, next: Issue) => {
    if (last.current === key) return
    last.current = key
    setIssue(next)
  }
  useEffect(() => {
    if (!active) return
    if (pendingStop) show('stop', stopIssue)
    else if (intervention) show(`manual:${selected?.id}:${intervention.attempt}`, {
      title: '摄谱等待人工接管', confirmLabel: '返回处理',
      message: intervention.last_summary || '请填写处理原因，选择下一步操作。',
    })
    else if (last.current === 'stop' || last.current.startsWith('manual:')) {
      last.current = ''
      setIssue(null)
    }
  }, [active, pendingStop, intervention, selected?.id])

  function outcome(task: CaptureTask) {
    if (task.status !== 'failed' || pendingStop) return
    if (task.failure_code?.endsWith('_stop_unconfirmed') ||
        isAcquisitionTask(task) && task.monitoring?.state.status === 'stop_unconfirmed') {
      show('stop', stopIssue)
      return
    }
    show(`failed:${task.id}`, { title: '摄谱失败', confirmLabel: '知道了',
      message: task.failure_message || '本轮摄谱未完成，请检查设备和采集条件。' })
  }

  function failure(error: unknown, stage: 'choose' | 'control' | 'step' | 'stop', fallback: string) {
    const code = error instanceof ApiError ? error.code ?? '' : ''
    const reason = error instanceof ApiError ? (error.details as { reason?: string } | undefined)?.reason : undefined
    if (pendingStop || code.endsWith('_stop_unconfirmed') || typeof reason === 'string' && reason.endsWith('_stop_unconfirmed')) {
      show('stop', stopIssue)
      return true
    }
    const device = /^(serial_|motor_|device_disconnected|acquisition_(start|frame)_failed|sample_frame_gap|sample_turn_|dispersion_(start|frame)_failed)/.test(code)
    if (!device && stage !== 'stop' && stage !== 'step') return false
    show(`failed:${selected?.id}`, { title: stage === 'stop' ? '停止摄谱失败' :
      stage === 'choose' ? '设备连接失败' : stage === 'step' && !device ? '无法更新摄谱状态' : '摄谱失败',
      message: error instanceof Error && error.message || fallback, confirmLabel: '知道了' })
    return true
  }

  return { outcome, failure, reset: () => { last.current = '' },
    dialog: active && issue && <ActionConfirmation options={{ ...issue, cancelLabel: null }}
      onAnswer={() => setIssue(null)} /> }
}
