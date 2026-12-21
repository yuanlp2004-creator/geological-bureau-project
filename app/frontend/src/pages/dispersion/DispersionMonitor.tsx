import { useHardwareStopRetry } from '../../stores/hardwareLockStore'
import type { DispersionTask } from '../../api'
import type { ReactNode } from 'react'
import { SpectroscopyConsole } from '../acquisition/SpectroscopyConsole'
import { SpectrumPlaceholder } from '../../components/SpectrumPlaceholder'
import { DispersionSpectrum } from './DispersionSpectrum'
import { runningStates, statusLabels } from './dispersionView'
import { captureStatusInput } from '../acquisition/spectroscopyStatus'
import { CaptureBandList } from '../acquisition/CaptureBandList'
import { useFixedSpectrumView } from '../../components/useFixedSpectrumView'

// 父页面统一持有草稿、选中项和请求状态。
type PanelProps = {
  focusPoint?: number | null
  focusRevision?: number
  lineBar: ReactNode
  bandInput?: ReactNode
  exposure: { start: number; end: number }
  showSavedSpectrum: boolean
  activeWorkspace: boolean
  onToast: (message: string) => void
  recordNumber?:number
  displayName?:string
  detailDock?: HTMLElement | null
  turnPages?: ReactNode
  view?: 'capture' | 'curve'
  finish?: () => void
  canFinish?: boolean
  workflowToolbar?: ReactNode
  lineEditToolbar?: ReactNode
  recordChoices?: { value: string; name: string }[]
  savedBands: { id: number; name: string; detail?: string }[]
  onRecordChoose?: (value: string) => void
  recordDisabled?: boolean
  active: DispersionTask | null
  formalTask?: DispersionTask | null
  onShowFormalTask: () => void
  start: (singleTurn?: boolean) => Promise<void>
  preheat: () => Promise<void>
  canStart: boolean
  canPreheat: boolean
  canExecute: boolean
  pause: () => Promise<void>
  resume: () => Promise<void>
  busy: boolean
  stop: () => Promise<void>
  selectedCcd: number
  setSelectedCcd: React.Dispatch<React.SetStateAction<number>>
  manualLine: number | null
  setManualLine: React.Dispatch<React.SetStateAction<number | null>>
  token: string
  canExport: boolean
  setLockedPoint: React.Dispatch<React.SetStateAction<number | null>>
}

export function DispersionMonitor({
  focusPoint, focusRevision, lineBar, bandInput,
  view = 'capture', exposure, showSavedSpectrum, activeWorkspace, displayName, recordNumber, onToast, detailDock, turnPages,
  finish, canFinish, workflowToolbar, lineEditToolbar, recordChoices, savedBands, onRecordChoose, recordDisabled,
  active,
  formalTask, onShowFormalTask,
  start,
  preheat,
  canStart,
  canPreheat,
  canExecute,
  pause,
  resume,
  busy,
  stop,
  selectedCcd,
  setSelectedCcd,
  manualLine,
  setManualLine,
  token,
  canExport,
  setLockedPoint,
}: PanelProps) {
  const fixed = useFixedSpectrumView()
  const running = Boolean(active && runningStates.has(active.status))
  const retryStop = useHardwareStopRetry('dispersion', active?.active_capture_id ?? active?.id)
  const isPreheat = Boolean(active?.condition.preheat)
  const formal = isPreheat ? formalTask : active
  const formalName = recordChoices?.find(item => item.value === String(formal?.id))?.name ?? formal?.name ?? active?.name
  const formalEnded = formal && ['completed', 'failed', 'stopped'].includes(formal.status)
  const enabled = Boolean(active && !busy && canExecute)
  const paused = active?.status === 'paused'
  const canPause = Boolean(active && canExecute && running && active.profile.transport !== 'serial')
  const canResume = enabled && paused
  const simulationTransport = canPause || (canExecute && paused && active?.profile.transport !== 'serial')
  const total = (active?.frame_count ?? 0) + (active?.dark_frame_count ?? 0)
  const captured = (active?.burn_frames_captured ?? 0) + (active?.dark_frames_captured ?? 0)
  const bands = view === 'curve' ? (recordChoices ?? []).map(choice => choice.value) : savedBands.map(band => String(band.id))
  const bandPosition = bands.indexOf(String(active?.id))
  const previousBand = bandPosition > 0 ? bands[bandPosition - 1] : undefined
  const nextBand = bandPosition >= 0 ? bands[bandPosition + 1] : undefined
  const chooseBand = (id?: string) => { if (!recordDisabled && id !== undefined) onRecordChoose?.(id) }
  const spectrum = (dock?: HTMLElement | null) => active && <DispersionSpectrum
    key={`${token}:${active.id}:${selectedCcd}:${showSavedSpectrum ? 'saved' : 'live'}`}
    active={active} token={token} ccd={selectedCcd} chooseCcd={setSelectedCcd}
    onPick={setLockedPoint} displayName={displayName ?? active.name} onToast={onToast}
    recordNumber={recordNumber ?? active.id} exposure={exposure} view={view} showSavedSpectrum={showSavedSpectrum}
    focusPoint={focusPoint} focusRevision={focusRevision} selectLine={setManualLine} selectedLine={manualLine} canPrint={canExport}
    context={{ fixed, scope: view === 'capture'
      ? `capture:${active.method_id}:${active.method_version}:${active.ccd_layout_id}:${active.capture_turn?.turn_index ?? 0}:${selectedCcd}`
      : `${view}:${active.condition.source_sha256 ?? 'native'}:${selectedCcd}`, detailDock: dock }}
    bandNavigation={{
      previous: () => chooseBand(previousBand), next: () => chooseBand(nextBand),
      canPrevious: !recordDisabled && previousBand !== undefined, canNext: !recordDisabled && nextBand !== undefined
    }} />
  if (view === 'curve') return <section className="legacy-view-center dispersion-curve-monitor" data-testid="dispersion-curve-monitor">
    {active ? spectrum(detailDock) : <SpectrumPlaceholder heading="暂无色散谱图">
      打开色散文件并选择谱带，或先在「色散摄谱」中采集谱图。
    </SpectrumPlaceholder>}
  </section>
  return (
    <SpectroscopyConsole className="dispersion-run-panel" recordTitle="色散谱带名" recordChoices={recordChoices} showRepeats={false}
      turnPages={turnPages}
      showSimulationTransport={simulationTransport} commandShortcuts={activeWorkspace}
      leadingActions={lineEditToolbar} topActions={workflowToolbar}
      recordValue={String(formal?.id ?? '')} onRecordChoose={onRecordChoose} recordDisabled={recordDisabled} repeats={1}
      context={isPreheat && <>
        <span>预热观察（不生成正式谱带）</span>
        <button type="button" disabled={busy || !canFinish || !formal} onClick={onShowFormalTask}>返回正式任务</button>
      </>}
      lineBar={lineBar} sampleInput={bandInput}
      finish={finish ? { run: finish, enabled: Boolean(canFinish), showInToolbar: true } : undefined}
      records={<CaptureBandList title="色散谱带" variant="band" rows={savedBands} showReturn={false}
        selected={isPreheat ? null : savedBands.find(item => item.id === active?.id)?.id ?? null}
        disabled={Boolean(recordDisabled)} onChoose={id => { if (id !== null) onRecordChoose?.(String(id)) }} />}
      viewLabel={showSavedSpectrum ? isPreheat ? '预热谱图 · 仅观察' : active?.status === 'completed'
        ? `已保存谱带 · ${displayName ?? active.name}` : '停止谱图 · 燃烧均值' : '实时谱图'}
      name={formal?.name ?? formalName} {...captureStatusInput(active)}
      start={{ run: start, enabled: enabled && canStart,
        disabledReason: retryStop ? '请先确认停机' : formalEnded && !canStart ? '请核对任务和转角状态' : undefined }}
      singleTurn={formal?.capture_turn?.multiple ? { run: () => start(true), enabled: enabled && canStart } : undefined}
      preheat={{ run: preheat, enabled: enabled && canPreheat }}
      pause={{ run: pause, enabled: canPause }}
      resume={{ run: resume, enabled: canResume }}
      stop={{ run: stop, unconfirmed: retryStop, required: retryStop || active?.active_capture_id !== undefined, enabled: Boolean(active && canExecute
        && (retryStop || active.active_capture_id !== undefined || running || active.status === 'paused' || active.status === 'stopping')) }}
      timingTask={active}
      progress={active ? [
        { label: '总进度', value: `${total ? (captured / total * 100).toFixed(1) : '0.0'}%`, current: captured, maximum: total },
        { label: '当前阶段', value: active.positioning ? '正在定位转角' : statusLabels[active.status] },
        { label: '燃烧帧 / 暗帧', value: `${active.burn_frames_captured}/${active.frame_count} · ${active.dark_frames_captured}/${active.dark_frame_count}` }
      ] : []}
      ccd={selectedCcd} ccdIndices={active?.ccd_indices ?? []} onCcdChange={setSelectedCcd} hash={active?.last_event?.details?.sha256}
      >
      {spectrum}
    </SpectroscopyConsole>
  )
}
