import { useEffect, useMemo, useRef, useState } from 'react'
import { api, type AcquisitionTask } from '../../api'
import type { CaptureObservationLines, CaptureObservationSource } from '../../api/acquisition'
import { ExposureIntervalInput } from '../../components/ExposureIntervalInput'
import { parseCcdCoordinate, roundHalfEven } from '../../components/legacyObservation'
import { SpectroscopyToolButton } from '../../components/SpectroscopyToolButton'
import { spectralLineMenuGroups } from '../../components/spectrumMenu'
import type { SpectrumPlotMarker } from '../../components/SpectrumPlot'
import { useButtonShortcuts } from '../../components/useButtonShortcuts'
import { CaptureLineBar } from './CaptureLineBar'

type Interval = [number, number]
type ReadScope = { key: string; source: CaptureObservationSource; canExpose: boolean; manualExposureOnly?: boolean }
type Options = {
  fixedView: boolean
  token: string; task: AcquisitionTask | null; turnIndex: number; ccd: number; ccdIndices: number[]
  chooseCcd: (index: number) => void; canReadMethods: boolean; active: boolean; canInspect: boolean
  readScope: ReadScope | null; defaultInterval: Interval; onToast: (message: string) => void
}

export function useCaptureObservation({ token, task, turnIndex, ccd, ccdIndices, chooseCcd,
  canReadMethods, active, canInspect, readScope, defaultInterval, fixedView, onToast }: Options) {
  const taskId = task?.id
  const methodKey = `${token}:${task?.task_kind}:${task?.method_id}:${task?.method_version}`
  const contextKey = `${methodKey}:${taskId}:${turnIndex}`
  const viewKey = `${contextKey}:${readScope?.key ?? 'live'}`
  const [snapshot, setSnapshot] = useState<{ key: string; data?: CaptureObservationLines; error?: string }>()
  const [selection, setSelection] = useState({ methodKey: '', id: '', viewKey: '' })
  const [manual, setManual] = useState<{ key: string; ccd: number; point: number }>()
  const [focusRevision, setFocusRevision] = useState(0)
  const [priorityLine, setPriorityLine] = useState(true)
  const [calibration, setCalibration] = useState<{ key: string; positions: Record<string, number> }>()
  const [calibrating, setCalibrating] = useState(false)
  const [override, setOverride] = useState<{ key: string; interval: Interval }>()
  const [loadedBand, setLoadedBand] = useState<{ key: string; values: number[]; interval: Interval }>()
  const [reading, setReading] = useState(false)
  const bandRequest = useRef<AbortController | null>(null)
  const calibrationRequest = useRef<AbortController | null>(null)
  const shortcuts = useRef<HTMLDivElement>(null)
  useButtonShortcuts(shortcuts, active)

  useEffect(() => {
    if (!active || !canReadMethods || !taskId || !task?.method_id) return
    const request = new AbortController()
    void api.acquisitionObservationLines(token, taskId, turnIndex, request.signal).then(data => {
      if (!request.signal.aborted) setSnapshot({ key: contextKey, data })
    }).catch(error => {
      if (!request.signal.aborted) setSnapshot({ key: contextKey, error: error instanceof Error ? error.message : '读取任务谱线失败' })
    })
    return () => request.abort()
  }, [active, canReadMethods, contextKey, taskId, task?.method_id, token, turnIndex])

  const loaded = active && canReadMethods && snapshot?.key === contextKey ? snapshot : undefined
  const methodLines = loaded?.data?.lines ?? []
  const selectedLine = methodLines.find(line => selection.methodKey === methodKey && line.id === selection.id)
  const lineId = selectedLine?.id ?? ''
  const positions = calibration?.key === viewKey ? calibration.positions : undefined
  const reference = methodLines.find(line => line.reference_baseline)
  const referenceOffset = (loaded?.data?.reference_offset ?? 0) + (reference ? (positions?.[reference.id] ?? reference.point_index) - reference.point_index : 0)
  const geometry = loaded?.data?.geometry
  const wavelengths = useMemo(() => {
    if (!geometry || geometry.ws_cof.length < 3) return undefined
    const [a, b, c] = geometry.ws_cof
    if (!a && !b) return undefined
    const start = ccd * geometry.points_per_ccd + geometry.gap_points.slice(0, ccd).reduce((sum, gap) => sum + gap, 0)
    return Array.from({ length: geometry.points_per_ccd }, (_, point) => {
      const step = start + point - referenceOffset
      const wave = a ? (Math.sqrt(b * b + 4 * a * (step - c)) - b) / (2 * a) : (step - c) / b
      return Number.isFinite(wave) ? wave : null
    })
  }, [geometry, ccd, referenceOffset])
  const bandKey = `${viewKey}:${ccd}:${lineId}`
  const followsLine = priorityLine || selection.viewKey === viewKey
  const defaultForLine = (!readScope?.manualExposureOnly && followsLine && selectedLine?.observation_interval) || defaultInterval
  const appliedBand = readScope?.canExpose && loadedBand?.key === bandKey ? loadedBand : undefined
  const activeOverride = readScope?.canExpose && override?.key === bandKey ? override.interval : undefined
  const exposure = appliedBand?.interval ?? defaultInterval
  const canChoose = canInspect && !calibrating

  useEffect(() => {
    calibrationRequest.current?.abort()
    calibrationRequest.current = null
    setCalibrating(false)
    return () => calibrationRequest.current?.abort()
  }, [active, viewKey])

  // Keep a fixed viewport on its CCD when the next record loads its method lines.
  useEffect(() => {
    if (loaded && selectedLine && priorityLine && !fixedView) chooseCcd(selectedLine.ccd_index)
  }, [loaded, contextKey])

  useEffect(() => {
    bandRequest.current?.abort()
    bandRequest.current = null
    setReading(false)
    if (!active || !readScope?.canExpose || !taskId || !selectedLine?.observation_interval) return
    if (defaultForLine[0] === defaultInterval[0] && defaultForLine[1] === defaultInterval[1]) return
    readExposure(defaultForLine)
    return () => bandRequest.current?.abort()
  }, [active, bandKey, readScope?.canExpose, taskId, defaultForLine[0], defaultForLine[1], defaultInterval[0], defaultInterval[1]])

  function readExposure(interval: Interval, temporary = false) {
    if (!taskId || !readScope?.canExpose) return
    bandRequest.current?.abort()
    const request = new AbortController()
    bandRequest.current = request
    setReading(true)
    void api.acquisitionObservationBand(token, taskId, readScope.source, ...interval, request.signal).then(data => {
      if (request.signal.aborted) return
      setLoadedBand({ key: bandKey, values: data.points, interval })
      setOverride(temporary ? { key: bandKey, interval } : undefined)
    }).catch(error => {
      if (!request.signal.aborted) onToast(error instanceof Error ? error.message : '读取曝光区间失败')
    }).finally(() => { if (!request.signal.aborted) setReading(false) })
  }

  const choose = (id: string) => {
    if (!canChoose) return
    setSelection({ methodKey, id, viewKey })
    setManual(undefined)
    if (id !== lineId) {
      setOverride(undefined)
      setLoadedBand(undefined)
    }
    setFocusRevision(value => value + 1)
    const line = methodLines.find(item => item.id === id)
    if (line) chooseCcd(line.ccd_index)
  }

  const locate = (value: string) => {
    const count = task?.layout.points_per_ccd ?? 0
    let target = parseCcdCoordinate(value)
    const waveText = value.trim()
    const wave = /^\d+(?:\.\d+)?$/.test(waveText) ? Number(waveText) : NaN
    // FmView.EdtWaveKeyPress delegates the wavelength limits to IsWaveInRange.
    if (target == null && geometry && wave >= 160 && wave <= 800 && geometry.ws_cof.length >= 3) {
      const [a, b, c] = geometry.ws_cof
      const step = (a * wave + b) * wave + c + referenceOffset
      for (const index of ccdIndices) {
        const leftStep = index * geometry.points_per_ccd + geometry.gap_points.slice(0, index).reduce((left, right) => left + right, 0)
        const relative = step - leftStep
        const point = roundHalfEven(relative)
        if (point >= 0 && relative <= count - 1) { target = { ccd: index, point }; break }
      }
    }
    if (!target || !ccdIndices.includes(target.ccd) || target.point < 0 || target.point >= count) {
      onToast('请输入当前谱带范围内的波长或 CCD,点位（从 1 起）')
      return
    }
    chooseCcd(target.ccd)
    setManual({ key: viewKey, ...target })
    setFocusRevision(revision => revision + 1)
  }

  const canCalibrate = canInspect && !reading && !calibrating && methodLines.length > 0 && Boolean(readScope)
  const correct = async (scope: 'reference' | 'all') => {
    if (!canCalibrate || !taskId || !readScope || (scope === 'reference' && !reference) || calibrationRequest.current) return
    const request = new AbortController()
    calibrationRequest.current = request
    setCalibrating(true)
    try {
      const result = await api.calibrateAcquisitionObservation(token, taskId, { ...readScope.source, scope,
        interval: activeOverride, prior_positions: positions ?? {} }, request.signal)
      if (request.signal.aborted) return
      const found = result.positions.filter(position => position.found === true)
      if (!found.length) return onToast(scope === 'reference' ? '当前谱图未找到参考峰' : '当前谱图未找到可校正的谱峰')
      setCalibration({ key: viewKey, positions: Object.fromEntries(result.positions.map(item => [item.id, item.point])) })
      const line = scope === 'reference' ? reference : methodLines.find(line => line.id === found[found.length - 1].id)
      if (selectedLine) setSelection(current => ({ ...current, viewKey }))
      else if (line) {
        setSelection({ methodKey, id: line.id, viewKey })
        chooseCcd(line.ccd_index)
      }
      setManual(undefined)
      setFocusRevision(revision => revision + 1)
      const failed = result.positions.filter(position => position.found === false).length
      onToast(scope === 'reference' ? '参考线已校正' : `已校正 ${found.length} 条谱线${failed ? `，${failed} 条未找到峰` : ''}`)
    } catch (error) {
      if (!request.signal.aborted) onToast(error instanceof Error ? error.message : '谱线校正失败')
    } finally {
      if (calibrationRequest.current === request) {
        calibrationRequest.current = null
        setCalibrating(false)
      }
    }
  }

  const markers: SpectrumPlotMarker[] = methodLines.flatMap(line => {
    if (line.ccd_index !== ccd) return []
    const corrected = positions?.[line.id]
    const point = corrected ?? line.point_index
    return [{ key: line.id, kind: 'located' as const, position: point + 1,
      label: `${line.element} ${line.actual_wavelength_nm ?? line.wavelength_nm} nm · ${corrected === undefined ? '保存位置' : '观察位置'} ${point + 1}`,
      select: canChoose ? () => choose(line.id) : undefined, selected: line.id === lineId }]
  })

  return {
    markers, focusRevision, chooseMarker: choose, reading, appliedBand, wavelengths,
    focusPoint: manual?.key === viewKey && manual.ccd === ccd ? manual.point
      : (selection.viewKey === viewKey || !fixedView && followsLine) && selectedLine?.ccd_index === ccd
        ? positions?.[selectedLine.id] ?? selectedLine.point_index : null,
    lineMenu: (id: string) => {
      const line = methodLines.find(item => item.id === id)
      if (!canChoose || !line) return undefined
      return spectralLineMenuGroups(methodLines, line, value => choose(value.id),
        { label: '优先显示', checked: priorityLine, run: () => setPriorityLine(value => !value) }, [], [
          { label: '还原实际位置', run: () => {
            const remaining = { ...positions }
            delete remaining[id]
            setCalibration({ key: viewKey, positions: remaining })
            choose(id)
          } },
          { label: '还原全部位置', run: () => { setCalibration(undefined); setManual(undefined); setFocusRevision(value => value + 1) } },
        ])
    },
    actions: <div ref={shortcuts} className="inspector-workflow-tools">
      <SpectroscopyToolButton icon="reference-correction" label="校参考线" aria-keyshortcuts="F5"
        disabled={!canCalibrate || !reference} onClick={() => void correct('reference')} />
      <SpectroscopyToolButton icon="line-correction" label="校正谱线" aria-keyshortcuts="F6"
        disabled={!canCalibrate} onClick={() => void correct('all')} />
    </div>,
    lineBar: <CaptureLineBar key={viewKey} lines={methodLines.map(line => ({ id: line.id,
      label: `${line.element} ${line.wavelength_nm}`, wavelength: line.actual_wavelength_nm ?? line.wavelength_nm }))}
      value={lineId} choose={choose} locate={locate} disabled={!canChoose}
      defaultExposure={task ? exposure.join('-') : ''} exposureDisabled={!readScope?.canExpose}
      unavailable={loaded?.error || (!canReadMethods ? '当前没有可定位的方法谱线' : loaded ? '本转角没有已关联谱线' : '等待当前任务的方法谱线')}
      exposureInput={readScope?.canExpose ? <ExposureIntervalInput key={bandKey} start={exposure[0]} end={exposure[1]}
        max={task?.burn_frame_count ?? 0} disabled={!canInspect || calibrating || reading}
        onCommit={(start, end) => readExposure([start, end], true)}
        onReset={() => {
          setOverride(undefined)
          if (defaultForLine[0] === defaultInterval[0] && defaultForLine[1] === defaultInterval[1]) setLoadedBand(undefined)
          else readExposure(defaultForLine)
        }} /> : undefined} />,
  }
}
