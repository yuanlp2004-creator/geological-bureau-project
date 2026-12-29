import { useEffect, useMemo, useRef, useState } from 'react'
import { api, type AcquisitionTask } from '../../api'
import type { CaptureObservationLines, CaptureObservationSource } from '../../api/acquisition'
import { ExposureIntervalInput } from '../../components/ExposureIntervalInput'
import { parseCcdCoordinate, roundHalfEven } from '../../components/legacyObservation'
import { SpectroscopyToolButton } from '../../components/SpectroscopyToolButton'
import { spectralLineMenuGroups } from '../../components/spectrumMenu'
import type { SpectrumPlotMarker } from '../../components/SpectrumPlot'
import { useButtonShortcuts } from '../../components/useButtonShortcuts'
import { ccdLeftStep, stepToWavelength } from '../../components/wavelength'
import { CaptureLineBar } from './CaptureLineBar'
import { displayLines } from '../../components/spectrumLineOrder'
import { bandSeries } from './captureWorkflow'

type Interval = [number, number]
type ReadScope = { key: string; source: CaptureObservationSource; canExpose: boolean; manualExposureOnly?: boolean }
type Options = {
  fixedView: boolean
  savedRepeat?: number
  canWrite?: boolean
  token: string; task: AcquisitionTask | null; turnIndex: number; ccd: number; ccdIndices: number[]
  chooseCcd: (index: number) => void; canReadMethods: boolean; active: boolean; canInspect: boolean
  readScope: ReadScope | null; defaultInterval: Interval; onToast: (message: string) => void
}

export function useCaptureObservation({ token, task, turnIndex, ccd, ccdIndices, chooseCcd,
  canReadMethods, active, canInspect, readScope, defaultInterval, fixedView, savedRepeat, canWrite, onToast }: Options) {
  const taskId = task?.id
  const methodKey = `${token}:${task?.task_kind}:${task?.method_id}:${task?.method_version}`
  const contextKey = `${methodKey}:${taskId}:${turnIndex}`
  const viewKey = `${contextKey}:${readScope?.key ?? 'live'}`
  // FmViewSingle uses one temporary set of lines for the open evaporation series.
  const evaporation = task?.task_kind === 'evaporation'
  const positionKey = evaporation
    ? `${methodKey}:${bandSeries(task) ?? task.excitation_condition.preheat_source_task_id ?? taskId}:${turnIndex}`
    : viewKey
  const snapshotKey = `${contextKey}:${savedRepeat ?? ''}`
  const [snapshot, setSnapshot] = useState<{ key: string; data?: CaptureObservationLines; error?: string }>()
  const [selection, setSelection] = useState({ methodKey: '', id: '', viewKey: '' })
  const [manual, setManual] = useState<{ key: string; ccd: number; point: number }>()
  const [focusRevision, setFocusRevision] = useState(0)
  const [positionRevision, setPositionRevision] = useState(0)
  const [priorityLine, setPriorityLine] = useState(true)
  const [calibration, setCalibration] = useState<{ key: string; positions: Record<string, number> }>()
  const [calibrating, setCalibrating] = useState(false)
  const [override, setOverride] = useState<{ key: string; interval: Interval }>()
  const [loadedBand, setLoadedBand] = useState<{ key: string; values: number[]; interval: Interval }>()
  const [reading, setReading] = useState(false)
  const bandRequest = useRef<AbortController | null>(null)
  const calibrationRequest = useRef<AbortController | null>(null)
  const shortcuts = useRef<HTMLDivElement>(null)
  const lineSelector = useRef<HTMLSelectElement>(null)
  useButtonShortcuts(shortcuts, active, lineSelector)

  useEffect(() => {
    if (!active || !canReadMethods || !taskId || !task?.method_id) return
    const request = new AbortController()
    void api.acquisitionObservationLines(token, taskId, turnIndex, request.signal, savedRepeat).then(data => {
      if (!request.signal.aborted) setSnapshot({ key: snapshotKey, data })
    }).catch(error => {
      if (!request.signal.aborted) setSnapshot({ key: snapshotKey, error: error instanceof Error ? error.message : '读取任务谱线失败' })
    })
    return () => request.abort()
  }, [active, canReadMethods, snapshotKey, taskId, task?.method_id, token, turnIndex, savedRepeat])

  const loaded = active && canReadMethods && snapshot?.key === snapshotKey ? snapshot : undefined
  const methodLines = loaded?.data?.lines ?? []
  const lineChoices = displayLines(methodLines)
  const inherited = loaded?.data?.inherited_from_sample_id
  const selectedLine = methodLines.find(line => selection.methodKey === methodKey && line.id === selection.id)
  const lineId = selectedLine?.id ?? ''
  const savedPositions = loaded?.data?.saved_positions
  const positions = calibration?.key === positionKey ? calibration.positions : savedPositions
  const reference = methodLines.find(line => line.reference_baseline)
  const referenceShift = reference ? (positions?.[reference.id] ?? reference.point_index) - reference.point_index : 0
  const referenceOffset = (loaded?.data?.reference_offset ?? 0) + referenceShift
  const geometry = loaded?.data?.geometry
  const wavelengths = useMemo(() => {
    if (!geometry || geometry.ws_cof.length < 3) return undefined
    const [a, b] = geometry.ws_cof
    if (!a && !b) return undefined
    const start = ccdLeftStep(ccd, geometry.points_per_ccd, geometry.gap_points)
    return Array.from({ length: geometry.points_per_ccd }, (_, point) =>
      stepToWavelength(start + point - referenceOffset, geometry.ws_cof))
  }, [geometry, ccd, referenceOffset])
  const bandKey = `${viewKey}:${ccd}:${lineId}`
  const followsLine = priorityLine || selection.viewKey === viewKey
  const defaultForLine = (!readScope?.manualExposureOnly && followsLine && selectedLine?.observation_interval) || defaultInterval
  const appliedBand = readScope?.canExpose && loadedBand?.key === bandKey ? loadedBand : undefined
  const activeOverride = readScope?.canExpose && override?.key === bandKey ? override.interval : undefined
  const exposure = appliedBand?.interval ?? defaultInterval
  const canChoose = canInspect && !calibrating

  // The task list hides the workbench without unmounting it.
  useEffect(() => {
    if (!active) setCalibration(undefined)
  }, [active])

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
        const leftStep = ccdLeftStep(index, geometry.points_per_ccd, geometry.gap_points)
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
      const revised = { ...positions }
      for (const item of result.positions) {
        const line = methodLines.find(line => line.id === item.id)
        if (line && (item.found === true || item.point !== (positions?.[item.id] ?? line.point_index))) revised[item.id] = item.point
      }
      setCalibration({ key: positionKey, positions: revised })
      const line = scope === 'reference' ? reference : methodLines.find(line => line.id === found[found.length - 1].id)
      if (selectedLine) setSelection(current => ({ ...current, viewKey }))
      else if (line) {
        setSelection({ methodKey, id: line.id, viewKey })
        chooseCcd(line.ccd_index)
      }
      setManual(undefined)
      setFocusRevision(revision => revision + 1)
      const failed = result.positions.filter(position => position.found === false).length
      onToast(scope === 'reference' ? '参考线已校正，同转角其余谱线的寻峰中心同步移动' : `已校正 ${found.length} 条谱线${failed ? `，${failed} 条未找到峰` : ''}`)
    } catch (error) {
      if (!request.signal.aborted) onToast(error instanceof Error ? error.message : '谱线校正失败')
    } finally {
      if (calibrationRequest.current === request) {
        calibrationRequest.current = null
        setCalibrating(false)
      }
    }
  }

  const samplePositions = task?.task_kind === 'sample' && savedRepeat != null
  const canEditPositions = Boolean(canCalibrate && canWrite && (evaporation || (samplePositions && savedPositions)))
  const moveLine = (line: NonNullable<typeof selectedLine>, point: number, restore = false) => {
    if ((!canEditPositions && !restore) || point < 0 || point >= (geometry?.points_per_ccd ?? 0)) return
    const next = { ...positions }
    const place = (item: typeof line, index: number) => {
      if (index < 0 || index >= (geometry?.points_per_ccd ?? 0)) return
      if ((evaporation || restore) && index === item.point_index) delete next[item.id]
      else next[item.id] = index
    }
    place(line, point)
    if (line.reference_baseline) {
      const delta = point - (positions?.[line.id] ?? line.point_index)
      for (const other of methodLines) {
        if (other.id === line.id) continue
        place(other, (positions?.[other.id] ?? other.point_index) + delta)
      }
    }
    setCalibration({ key: positionKey, positions: next })
    choose(line.id)
  }
  const point = selectedLine ? positions?.[selectedLine.id] ?? selectedLine.point_index : -1
  const canNudge = (direction: -1 | 1) => Boolean(canEditPositions && selectedLine
    && point + direction >= 0 && point + direction < (geometry?.points_per_ccd ?? 0))
  const nudge = (direction: -1 | 1) => { if (selectedLine && canNudge(direction)) moveLine(selectedLine, point + direction) }
  useEffect(() => {
    if (!canEditPositions || !selectedLine) return
    const keydown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || !event.ctrlKey || event.altKey || event.metaKey || event.shiftKey
        || !['ArrowLeft', 'ArrowRight'].includes(event.key)
        || (event.target instanceof Element && event.target.closest('input,select,textarea,[contenteditable],[role="menu"]')
          && event.target !== lineSelector.current)
        || document.querySelector('dialog[open], [aria-modal="true"]')) return
      event.preventDefault()
      nudge(event.key === 'ArrowLeft' ? -1 : 1)
    }
    window.addEventListener('keydown', keydown)
    return () => window.removeEventListener('keydown', keydown)
  })
  const changed = Boolean(positions && savedPositions
    && [...Object.keys(positions), ...Object.keys(savedPositions)].some(id => positions[id] !== savedPositions[id]))
  const save = async () => {
    if (!samplePositions || !canEditPositions || !changed || !taskId || !positions || !savedPositions || calibrationRequest.current) return
    const request = new AbortController()
    calibrationRequest.current = request
    setCalibrating(true)
    try {
      const result = await api.saveAcquisitionPositions(token, taskId, turnIndex, savedRepeat, positions, savedPositions, request.signal)
      if (request.signal.aborted) return
      setSnapshot(current => current?.key === snapshotKey && current.data
        ? { ...current, data: { ...current.data, saved_positions: result.positions, inherited_from_sample_id: undefined } } : current)
      setCalibration(undefined)
      setPositionRevision(revision => revision + 1)
      onToast('已保存寻峰中心。同批后续样品沿用中心，在扫描范围内重新寻峰')
    } catch (error) {
      if (!request.signal.aborted) onToast(error instanceof Error ? error.message : '保存谱线位置失败')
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
      label: `${line.element} ${line.actual_wavelength_nm ?? line.wavelength_nm} nm · ${corrected === undefined ? '方法位置' : corrected !== savedPositions?.[line.id] ? '观察位置' : inherited ? '同批沿用位置' : '样品保存位置'} ${point + 1}`,
      select: canChoose ? () => choose(line.id) : undefined, selected: line.id === lineId }]
  })

  return {
    markers, focusRevision, chooseMarker: choose, reading, appliedBand, wavelengths,
    previewCenters: samplePositions && changed && positions ? [{ turn_index: turnIndex, positions }] : undefined,
    followingLine: Boolean(selectedLine && selectedLine.ccd_index === ccd && selection.viewKey === viewKey),
    positionRevision, inherited: Boolean(inherited && !changed),
    // The display subtracts the reference displacement. Spectrum outputs add a step offset.
    observationAxis: evaporation && wavelengths ? { wavelengths, offsetPoints: -referenceOffset } : undefined,
    focusPoint: manual?.key === viewKey && manual.ccd === ccd ? manual.point
      : (selection.viewKey === viewKey || !fixedView && followsLine) && selectedLine?.ccd_index === ccd
        ? positions?.[selectedLine.id] ?? selectedLine.point_index : null,
    lineMenu: (id: string) => {
      const line = methodLines.find(item => item.id === id)
      if (!canChoose || !line) return undefined
      return spectralLineMenuGroups(lineChoices, line, value => choose(value.id),
        { label: '优先显示', checked: priorityLine, run: () => setPriorityLine(value => !value) }, [], [
          ...(samplePositions && canEditPositions && manual?.key === viewKey && manual.ccd === line.ccd_index ?
            [{ label: '移到当前定位点', run: () => moveLine(line, manual.point) }] : []),
          { label: '还原实际位置', run: () => {
            if (evaporation || samplePositions) {
              moveLine(line, line.point_index + (line.reference_baseline ? 0 : referenceShift), true)
              return
            }
            const remaining = { ...positions }
            delete remaining[id]
            setCalibration({ key: positionKey, positions: remaining })
            choose(id)
          } },
          { label: '还原全部位置', run: () => { setCalibration({ key: positionKey, positions: {} }); setManual(undefined); setFocusRevision(value => value + 1) } },
        ])
    },
    actions: <div ref={shortcuts} className="inspector-workflow-tools">
      <SpectroscopyToolButton icon="reference-correction" label="校参考线" aria-keyshortcuts="F5"
        disabled={!canCalibrate || !reference} onClick={() => void correct('reference')} />
      <SpectroscopyToolButton icon="line-correction" label="校正谱线" aria-keyshortcuts="F6"
        disabled={!canCalibrate} onClick={() => void correct('all')} />
      {(evaporation || samplePositions) && canWrite && <div className="capture-line-adjustments" role="group" aria-label="手动校线">
        <button type="button" className="secondary-button inspector-icon-button" aria-label="谱线左移一点"
          title={evaporation ? '向短波移动一点（Ctrl+←），仅本次观察有效' : '谱线左移一点（Ctrl+←）'}
          disabled={!canNudge(-1)} onClick={() => nudge(-1)}>←</button>
        <button type="button" className="secondary-button inspector-icon-button" aria-label="谱线右移一点"
          title={evaporation ? '向长波移动一点（Ctrl+→），仅本次观察有效' : '谱线右移一点（Ctrl+→）'}
          disabled={!canNudge(1)} onClick={() => nudge(1)}>→</button>
        {samplePositions && <button type="button" className="secondary-button capture-position-save"
          title={`${inherited ? '已沿用同批样品记录 ' + inherited + ' 的校正。' : ''}保存寻峰中心。同批后续样品在相同方法版本和转角下沿用中心，各自重新寻峰`}
          disabled={!canEditPositions || !changed} onClick={() => void save()}>保存位置</button>}
      </div>}
    </div>,
    lineBar: <CaptureLineBar key={viewKey} lineSelector={lineSelector} lines={lineChoices.map(line => ({ id: line.id,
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
