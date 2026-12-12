import { useCallback, useLayoutEffect, useRef, useState } from 'react'
import { api, type AnalysisRun } from '../../api'
import { latestMeasurementResult, type MeasurementCalibration } from '../../api/analysis'
import { reportInvalidNumericInput } from '../../components/NumericInput'
import type { useWorkbenchVisit } from '../../stores/workbenchStore'
import type { useAnalysisOptions } from './useAnalysisOptions'

type RunActionsOptions = {
  token: string
  visit: ReturnType<typeof useWorkbenchVisit>
  selected: AnalysisRun | null
  canExecute: boolean
  canIntervene: boolean
  canQuality: boolean
  loadOptions: ReturnType<typeof useAnalysisOptions>['loadOptions']
  onRunChange: (run: AnalysisRun) => void
  setManager: (view: 'review' | null) => void
  onToast: (message: string) => void
}

export function useAnalysisRunActions({
  token, visit, selected, canExecute, canIntervene, canQuality, loadOptions, onRunChange, setManager, onToast,
}: RunActionsOptions) {
  const [busy, setBusy] = useState(false)
  const [paused, setPaused] = useState(false)
  const [calculationRunId, setCalculationRunId] = useState<number | null>(null)
  const [adjustedPosition, setAdjustedPosition] = useState<number | null>(null)
  const [reason, setReason] = useState('人工复核峰位')
  const epoch = useRef(0)
  const mounted = useRef(false)
  const pending = useRef<Promise<unknown> | null>(null)
  const cancelIntent = useRef(false)
  const observation = useRef<{ sample: number; line: string; displayed: () => void; finish: () => void } | null>(null)
  const observationReady = useCallback((sample: number, line: string) => {
    const waiting = observation.current
    if (waiting?.sample === sample && waiting.line === line) waiting.displayed()
  }, [])
  const waitForObservation = (sample: number, line: string, delay: number) => new Promise<void>(resolve => {
    let timer: number | undefined
    const finish = () => {
      window.clearTimeout(timer)
      observation.current = null
      resolve()
    }
    observation.current = { sample, line, finish, displayed: () => {
      timer ??= window.setTimeout(finish, delay)
    } }
  })
  const ticket = useCallback(() => {
    const generation = epoch.current
    return () => mounted.current && epoch.current === generation
  }, [])
  useLayoutEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      epoch.current++
      cancelIntent.current = true
      observation.current?.finish()
    }
  }, [token, visit])

  const update = useCallback((next: AnalysisRun) => {
    onRunChange(next)
    if (next.checkpoint?.status === 'pending') {
      setAdjustedPosition(next.checkpoint.automatic_position)
      setManager('review')
    }
  }, [onRunChange, setManager])

  const invalidate = () => {
    epoch.current++
    cancelIntent.current = true
    observation.current?.finish()
  }
  const pause = () => {
    cancelIntent.current = true
    observation.current?.finish()
    setPaused(true)
  }

  const mutate = async (operation: () => Promise<AnalysisRun>, success: string, measurement?: 'advance' | 'intervene',
    reportError?: (error: unknown) => void) => {
    if (pending.current) {
      onToast('上一操作仍在完成，请稍后重试')
      return false
    }
    const valid = ticket()
    const previousMessages = selected?.messages ?? []
    let lastMessageId = previousMessages[previousMessages.length - 1]?.id ?? 0
    const handleReferenceWarning = (next: AnalysisRun) => {
      const lastIndex = next.messages.length - 1
      for (let index = lastIndex; index >= 0 && next.messages[index].id > lastMessageId; index--) {
        const message = next.messages[index]
        if (message.code !== 'analysis.reference_shift_warning') continue
        onToast(message.message)
        if (next.status === 'running') pause()
        break
      }
      lastMessageId = next.messages[lastIndex]?.id ?? lastMessageId
    }
    setBusy(true)
    const work = (async () => {
      const measurementOptions = measurement ? await loadOptions() : null
      if (!valid() || (measurement && !measurementOptions) || (measurement === 'advance' && cancelIntent.current)) return false
      const preferences = measurementOptions?.preferences
      let next = await operation()
      if (!valid()) return false
      update(next)
      if (measurement) handleReferenceWarning(next)
      while (measurement === 'advance' && !cancelIntent.current && !next.slow_mode && next.status === 'running' && valid()) {
        const last = latestMeasurementResult(next.line_results)
        if (last && preferences?.look_band && preferences.wait_time_ms > 0)
          await waitForObservation(last.sample_position, last.line_id, preferences.wait_time_ms)
        if (!valid() || cancelIntent.current) break
        next = await api.stepAnalysisRun(token, next.id)
        if (!valid()) return false
        update(next)
        handleReferenceWarning(next)
      }
      if (valid() && measurement && next.status === 'completed') {
        setManager(null)
        setCalculationRunId(next.id)
      }
      if (valid() && next.status === 'completed' && !next.quality.latest_snapshot && canQuality) {
        next = await api.recalculateAnalysisQuality(token, next.id)
        if (!valid()) return false
        update(next)
      }
      if (valid() && success) onToast(success)
      return valid()
    })()
    pending.current = work
    try {
      return await work
    } catch (error) {
      if (valid()) {
        if (reportError) reportError(error)
        else onToast(error instanceof Error ? error.message : '分析操作失败')
      }
      return false
    } finally {
      if (pending.current === work) pending.current = null
      if (valid()) setBusy(false)
    }
  }
  const act = async (action: 'start' | 'step' | 'cancel', calibration?: MeasurementCalibration) => {
    if (!selected || !canExecute) return
    const id = selected.id
    if (action === 'cancel') {
      cancelIntent.current = true
      observation.current?.finish()
      const valid = ticket()
      await pending.current?.catch(() => { })
      try {
        const next = await api.cancelAnalysisRun(token, id)
        if (valid()) update(next)
        return valid()
      } catch (error) {
        if (valid()) onToast(error instanceof Error ? error.message : '取消失败，请重试')
        return false
      }
    }
    if (action === 'start' && !calibration) return onToast('请先校参考线（F5），再校正谱线（F6）')
    cancelIntent.current = false
    setPaused(false)
    await mutate(() => calibration && action === 'start'
      ? api.startAnalysisRun(token, id, calibration) : api.stepAnalysisRun(token, id), '', 'advance')
  }
  const intervene = async (action: 'accept' | 'discard') => {
    if (!selected || !canIntervene) return onToast('当前账户没有人工干预权限')
    if (action === 'accept' && !reportInvalidNumericInput(document.querySelector('.checkpoint-controls')))
      return onToast('请先修正调整后的峰位')
    await mutate(
      () =>
        api.interveneAnalysisRun(token, selected.id, {
          action,
          adjusted_position: action === 'accept' ? adjustedPosition : null,
          reason
        }),
      '慢进检查点已处理',
      'intervene'
    )
  }

  return {
    busy, setBusy, paused, setPaused, pause, calculationRunId, setCalculationRunId,
    adjustedPosition, setAdjustedPosition, reason, setReason,
    ticket, invalidate, hasPendingOperation: () => pending.current !== null, update, mutate, act, intervene, observationReady,
  }
}
