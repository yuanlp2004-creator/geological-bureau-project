import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { api, type DispersionLine } from '../../api'
import { ExposureIntervalInput } from '../../components/ExposureIntervalInput'
import { activeCaptureTask } from '../acquisition/captureConnection'
import { minDispersionFitLines } from './dispersionView'
import { SpectroscopyToolButton } from '../../components/SpectroscopyToolButton'
import { CaptureLineBar } from '../acquisition/CaptureLineBar'
import { parseCcdCoordinate } from '../../components/legacyObservation'
import { ContextMenu, useContextMenu } from '../../components/ContextMenu'
import { spectralLineMenuGroups } from '../../components/spectrumMenu'
import type { useDispersionTasks } from './useDispersionTasks'

export function useDispersionLines(workspace: ReturnType<typeof useDispersionTasks>, view: 'capture' | 'curve',
  token: string, canWrite: boolean, onToast: (message: string) => void) {
  const { active, selectedCcd, setSelectedCcd, change, busy, runningTask, ticket } = workspace
  const [processingOpen, setProcessingOpen] = useState(false)
  useEffect(() => setProcessingOpen(false), [active?.id])
  const lineMenu = useContextMenu<{ taskId: number; lineId: number }>()
  const [prioritizeLine,setPrioritizeLine] = useState(true)
  const [lockedPoint, setLockedPoint] = useState<number | null>(null)
  useEffect(() => { setLockedPoint(null) }, [active?.id])
  const [manualLine, setManualLine] = useState<number | null>(null)
  const lineSelector = useRef<HTMLSelectElement>(null)
  const [targetPoint,setTargetPoint]=useState<{ccd:number;point:number}|null>(null)
  const [focusRevision, setFocusRevision] = useState(0)
  useEffect(()=>setTargetPoint(null),[active?.id])
  const [selectedExposure, setSelectedExposure] = useState<{ taskId: number; start: number; end: number } | null>(null)
  const availableViewFrames = active?.condition.source_record_id ? active.frame_count : active?.burn_frames_captured ?? 0
  const exposure = selectedExposure && selectedExposure.taskId === active?.id && selectedExposure.end <= availableViewFrames
    ? selectedExposure : { start: 1, end: Math.max(1, availableViewFrames) }
  useEffect(() => { setSelectedExposure(null) }, [active?.id])
  useEffect(() => {
    setManualLine(current => active?.lines.some(line => line.id === current && line.ccd_index === selectedCcd) ? current : null)
  }, [active?.id, active?.lines, selectedCcd])
  const canInspectSaved = Boolean(active && availableViewFrames && (view === 'curve'
    ? !activeCaptureTask([active])
    : ['completed', 'stopped', 'failed'].includes(active.status)))
  const canEditLines = view === 'curve' && Boolean(active && canInspectSaved && !active.condition.preheat && canWrite && !busy && !runningTask)
  const addPoint = () => {
    if (!canEditLines || lockedPoint === null) return
    return change(async id => {
      const line=await api.addDispersionPoint(token,id,selectedCcd,lockedPoint)
      setManualLine(line.id)
    }, '谱线已增加，请在拟合窗口填写已知波长')
  }
  // A direct CCD coordinate or a newly selected marker takes precedence over
  // any older wavelength lookup, even on the same task.
  const locationRequest = useRef(0)
  useLayoutEffect(() => () => { locationRequest.current++ }, [active?.id, view, selectedCcd, manualLine, lockedPoint])
  const locateCoordinate = async (value:string) => {
    if (!active || busy || runningTask) return
    const currentTask = ticket()
    const request = ++locationRequest.current
    const valid = () => currentTask() && request === locationRequest.current
    try {
      const parsed=parseCcdCoordinate(value)
      const coordinate=parsed ? {ccd_index:parsed.ccd,point_index:parsed.point}
        : view === 'curve' && /^\d+(?:\.\d+)?$/.test(value.trim()) && Number(value)>0
          ? await api.dispersionCoordinate(token,active.id,Number(value)) : null
      if (!valid()) return
      if (!coordinate || !active.ccd_indices.includes(coordinate.ccd_index) || coordinate.point_index>=active.layout.points_per_ccd)
        return onToast(view === 'capture' ? '请输入当前谱带内的 CCD,点位（均从1起）'
          : '请输入有效波长或 CCD,点位（均从1起），且应在当前谱带范围内')
      setManualLine(null);setSelectedCcd(coordinate.ccd_index)
      setTargetPoint({ccd:coordinate.ccd_index,point:coordinate.point_index})
      setFocusRevision(value => value + 1)
    } catch(error) {if(valid())onToast(error instanceof Error?error.message:'谱线定位失败')}
  }
  const updateLine = (line: DispersionLine, action: 'locate' | 'short' | 'long' | 'save' | 'restore') =>
    canEditLines && change((id) =>
      action === 'locate'
        ? api.locateDispersionLine(token, id, line.id)
        : action === 'short' || action === 'long'
          ? api.moveDispersionLine(token, id, line.id, action)
          : action === 'save'
            ? api.saveDispersionLinePosition(token, id, line.id)
            : api.restoreDispersionLinePosition(token, id, line.id)
    )
  const locateAll = () => change(async id => {
    const result = await api.locateAllDispersionLines(token, id, true)
    onToast(result.all_succeeded ? `已定位 ${result.located.length} 条谱线` :
      `定位完成：${result.located.length} 条成功，${result.errors.length} 条失败；失败谱线位置未改变。${result.errors[0]?.message ?? ''}`)
  })
  const removeLine = (lineId: number) => {
    if (!canEditLines) return
    return change(async id => {await api.deleteDispersionLine(token,id,lineId);setManualLine(null)}, '谱线已删除')
  }
  const lineActions = <>
    <SpectroscopyToolButton icon="add-line" label="增加谱线"
      aria-keyshortcuts={view === 'curve' ? 'Control+Alt+A' : undefined}
      disabled={!canEditLines || lockedPoint === null} onClick={()=>void addPoint()}/>
    <SpectroscopyToolButton icon="delete-line" label="删除谱线"
      aria-keyshortcuts={view === 'curve' ? 'Control+Alt+D' : undefined} disabled={!canEditLines || manualLine === null}
      onClick={()=>{if(manualLine!==null)void removeLine(manualLine)}}/>
  </>
  const curveActions = <div className="inspector-workflow-tools" role="group" aria-label="色散谱线操作">
    <SpectroscopyToolButton icon="line-correction" label="校正谱线"
      aria-keyshortcuts="F6"
      disabled={!canEditLines || !active?.lines.length || !active.burn_frames_captured} onClick={()=>void locateAll()}/>
    <SpectroscopyToolButton icon="fit-curve" label="拟合曲线"
      aria-description={view === 'curve' && (active?.lines.length ?? 0) < minDispersionFitLines ? '至少选取 4 条谱线' : undefined}
      disabled={!canEditLines || (active?.lines.length ?? 0) < minDispersionFitLines}
      onClick={()=>setProcessingOpen(true)} aria-pressed={processingOpen}/>
  </div>
  const focusedLine=view === 'curve' ? active?.lines.find(line=>line.id===manualLine&&line.ccd_index===selectedCcd) : undefined
  const focusPoint=focusedLine && prioritizeLine ? focusedLine.located_position??focusedLine.expected_position : targetPoint?.ccd===selectedCcd?targetPoint.point:null
  const lineBar = <CaptureLineBar lineSelector={lineSelector} locate={value => void locateCoordinate(value)} coordinateOnly={view === 'capture'}
    lines={view === 'curve' ? active?.lines.map(line => ({ id: String(line.id), label: `${line.element} ${line.wavelength_nm || '待填波长'}`, wavelength: line.wavelength_nm })) : []}
    value={view !== 'curve' || manualLine === null ? '' : String(manualLine)} disabled={!canInspectSaved || busy || Boolean(runningTask)}
    choose={id => {
      const line = active?.lines.find(line => String(line.id) === id)
      setManualLine(line?.id ?? null)
      if (line) setSelectedCcd(line.ccd_index)
    }}
    exposureInput={<ExposureIntervalInput key={active?.id}
      start={exposure.start} end={canInspectSaved ? exposure.end : active?.frame_count ?? exposure.end}
      max={availableViewFrames} disabled={!canInspectSaved || busy || Boolean(runningTask)}
      onCommit={(start, end) => { if (active) setSelectedExposure({ taskId: active.id, start, end }) }} />} />

  const openLineMenu = (event: React.MouseEvent) => {
    const target = event.target as Element
    const marker = target.closest('[data-marker-key]') as HTMLElement | null
    const row = target.closest('[data-line-id]') as HTMLElement | null
    if (!marker && !row) return
    const identifier = Number(marker?.getAttribute('data-marker-key')?.split('-')[0] ?? row?.dataset.lineId)
    const line = active?.lines.find(line => line.id === identifier)
    if (!active || !line) return
    setManualLine(line.id);setSelectedCcd(line.ccd_index)
    lineMenu.open(event, { taskId: active.id, lineId: line.id })
  }
  const moveKey = (event: React.KeyboardEvent) => {
    if (!canEditLines || processingOpen || event.defaultPrevented || event.nativeEvent.isComposing ||
      !event.ctrlKey || event.altKey || event.shiftKey || event.metaKey || !['ArrowLeft','ArrowRight'].includes(event.key) ||
      (event.target !== lineSelector.current && (event.target as Element).closest('input,select,textarea,[contenteditable],[role="menu"]')) ||
      document.querySelector('dialog[open], [aria-modal="true"]')) return
    const line = active?.lines.find(line => line.id === manualLine)
    if (line) {event.preventDefault();void updateLine(line,event.key === 'ArrowLeft' ? 'short' : 'long')}
  }
  const orderedLines = active?.legacy_lines?.map(row=>active.lines.find(line=>line.id===row.line_id)!).filter(Boolean) ?? active?.lines ?? []
  const menuLine = orderedLines.find(line => line.id === lineMenu.target?.data.lineId)
  const positionMenu = lineMenu.target && menuLine && active?.id === lineMenu.target.data.taskId &&
    <ContextMenu target={lineMenu.target} close={lineMenu.close} label="谱线位置菜单"
      groups={spectralLineMenuGroups(orderedLines, menuLine, line => { setManualLine(line.id); setSelectedCcd(line.ccd_index) },
        { label: '优先显示', checked: prioritizeLine, run: () => setPrioritizeLine(value => !value) },
        view === 'curve' ? [{ label: '删除谱线', disabled: !canEditLines, run: () => void removeLine(menuLine.id) }] : [], view === 'curve' ? [
          { label: '还原实际位置', disabled: !canEditLines || menuLine.saved_position == null, run: () => void updateLine(menuLine, 'restore') },
          ...(['restore', 'save'] as const).map(action => ({ label: action === 'save' ? '保存全部位置' : '还原全部位置',
            disabled: !canEditLines, run: () => void change(id => api.allDispersionPositions(token, id, action), action === 'save' ? '全部位置已保存' : '全部位置已还原') }))
        ] : [])} />
  return {
    lineActions, lineBar, curveActions, focusRevision, focusPoint, canInspectSaved, exposure, manualLine, setManualLine,
    setLockedPoint, openLineMenu, moveKey, positionMenu, processingOpen, setProcessingOpen, lineSelector
  }
}
