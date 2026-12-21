import { useCallback, useLayoutEffect, useRef, useState } from 'react'
import { api, type AnalysisRun } from '../../api'
import { getAnalysisSpectrum, latestMeasurementResult, type MeasurementCalibration } from '../../api/analysis'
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
  const epoch = useRef(0)
  const mounted = useRef(false)
  const pending = useRef<Promise<unknown> | null>(null)
  const cancelIntent = useRef(false)
  const observation = useRef<{
    runId: number; sample: number; line: string; displayed: () => void; finish: () => void
    read?: ReturnType<typeof getAnalysisSpectrum>
  } | null>(null)
  const readObservation = useCallback((runId: number, sample: number, line: string | null) => {
    const waiting = observation.current
    if (waiting?.read && waiting.runId === runId && waiting.sample === sample && waiting.line === line) {
      const read = waiting.read
      waiting.read = undefined
      return read
    }
    return getAnalysisSpectrum(token, runId, sample, line)
  }, [token])
  const observationReady = useCallback((sample: number, line: string, failed = false) => {
    const waiting = observation.current
    if (waiting?.sample !== sample || waiting.line !== line) return
    if (failed) {
      cancelIntent.current = true
      waiting.finish()
      setPaused(true)
    } else waiting.displayed()
  }, [])
  const waitForObservation = (runId: number, sample: number, line: string, delay: number) => new Promise<void>(resolve => {
    let timer: number | undefined
    const finish = () => {
      window.clearTimeout(timer)
      observation.current = null
      resolve()
    }
    // The step has committed. Start its verified read while React updates
    // the desk. Only a displayed observation starts the configured delay.
    const read = getAnalysisSpectrum(token, runId, sample, line)
    void read.catch(() => {}) // The desk handles the error unless closed or paused first.
    observation.current = { runId, sample, line, read, finish, displayed: () => {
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
      setAdjustedPosition(null)
      setManager(null)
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

  const mutate = async (operation: () => Promise<AnalysisRun>, success: string, measurement?: 'advance' | 'resume' | 'intervene',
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
      if (!valid() || (measurement && (!measurementOptions || cancelIntent.current))) return false
      const preferences = measurementOptions?.preferences
      const monitor = Boolean(preferences?.look_band && canIntervene)
      let next = await operation()
      if (!valid()) return false
      if (measurement !== 'resume') {
        update(next)
        if (measurement) handleReferenceWarning(next)
      }
      // Resume commits the displayed line directly. Each subsequent delay starts
      // after the desk has loaded the matching sample, line and exposure.
      while (measurement && valid() && !cancelIntent.current && (next.status === 'running' || next.status === 'paused')) {
        const checkpoint = next.checkpoint?.status === 'pending' ? next.checkpoint : null
        if ((checkpoint || next.slow_mode) && !canIntervene) {
          onToast('当前批次需要慢进人工干预权限')
          break
        }
        if (next.status === 'paused' && !checkpoint) break
        next = await api.stepAnalysisRun(token, next.id, monitor || checkpoint
          ? { monitor, observed_checkpoint_id: checkpoint?.id } : undefined)
        if (!valid()) return false
        update(next)
        handleReferenceWarning(next)
        if (cancelIntent.current || !preferences?.look_band) continue
        const observed = next.checkpoint?.status === 'pending' ? next.checkpoint
          : next.status === 'running' ? latestMeasurementResult(next.line_results) : null
        if (observed)
          await waitForObservation(next.id, observed.sample_position, observed.line_id, preferences.wait_time_ms)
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
      if (valid() && next.status === 'failed' && measurement) {
        onToast(next.failure_message || '测量未完成，请检查测量记录')
        return false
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
    const checkpoint = selected.checkpoint
    if (action === 'start' && calibration) {
      await mutate(() => api.startAnalysisRun(token, id, calibration), '', 'advance')
    } else if (checkpoint?.status === 'pending' && adjustedPosition !== null) {
      if (!canIntervene) return onToast('当前账户没有人工干预权限')
      // An untouched pause stays automatic. Returning a moved marker to its
      // original point explicitly discards the edit when measurement resumes.
      const restored = adjustedPosition === checkpoint.automatic_position
      await mutate(() => api.interveneAnalysisRun(token, id, {
        action: restored ? 'discard' : 'accept',
        checkpoint_id: checkpoint.id,
        adjusted_position: restored ? null : adjustedPosition,
        reason: restored ? '谱图上还原自动峰位' : '暂停测量时在谱图上手动调整峰位',
      }), '', 'intervene')
    } else await mutate(async () => selected, '', 'resume')
  }

  return {
    busy, setBusy, paused, setPaused, pause, calculationRunId, setCalculationRunId,
    adjustedPosition, setAdjustedPosition,
    ticket, invalidate, hasPendingOperation: () => pending.current !== null, update, mutate, act, observationReady, readObservation,
  }
}
