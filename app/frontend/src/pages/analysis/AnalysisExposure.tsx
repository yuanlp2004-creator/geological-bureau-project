import { useEffect, useRef, useState } from 'react'
import { getAnalysisSpectrum, type AnalysisSpectrum } from '../../api/analysis'
import { ExposureIntervalInput } from '../../components/ExposureIntervalInput'

type Interval = [number, number]

export function useAnalysisExposure(token: string, runId: number | undefined, sample: number,
  lineId: string | null, bandPosition: number, observation: AnalysisSpectrum | null) {
  const [result, setResult] = useState<{ base: AnalysisSpectrum; slot: number; data: AnalysisSpectrum } | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const version = useRef(0)
  useEffect(() => {
    setResult(null); setBusy(false); setError('')
    return () => { version.current++ }
  }, [token, runId, sample, lineId, bandPosition, observation])
  const band = observation?.bands[bandPosition]
  const count = band?.observation_frame_count ?? 0
  const applied = result?.base === observation && result?.slot === bandPosition ? result.data : null
  const reset = () => { version.current++; setResult(null); setBusy(false); setError('') }
  const apply = async ([start, end]: Interval) => {
    if (!runId || !observation || !count || busy) return
    const ticket = ++version.current
    setBusy(true); setError('')
    try {
      const data = await getAnalysisSpectrum(token, runId, sample, lineId, { bandPosition, start, end })
      if (ticket === version.current) setResult({ base: observation, slot: bandPosition, data })
    } catch (failure) {
      if (ticket === version.current) setError(failure instanceof Error ? failure.message : '读取观察曝光区间失败')
    } finally {
      if (ticket === version.current) setBusy(false)
    }
  }
  return { band: applied?.bands[bandPosition] ?? band, interval: applied?.exposure_interval ?? null, count, busy, error, apply, reset }
}

export function AnalysisExposureControls({ count, interval, busy, disabled, onApply, onReset }: {
  count: number; interval?: Interval | null; busy: boolean; disabled?: boolean
  onApply: (value: Interval) => void; onReset: () => void
}) {
  return <label><span>曝光区间:</span><ExposureIntervalInput start={interval?.[0] ?? 1} end={interval?.[1] ?? count}
    max={count} disabled={busy || disabled} onCommit={(start, end) => onApply([start, end])} onReset={onReset} /></label>
}
