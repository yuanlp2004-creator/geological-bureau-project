import { PageFileActions } from '../../components/PageFileActions'
import { RowSelectionArrow } from '../../components/RowSelectionArrow'
import { formatSpectrumTime } from '../../components/dateFormat'
import { OpenLegacyFile } from '../../components/OpenLegacyFile'
import { useConfirmation } from '../../components/ActionConfirmation'
import { RefreshCw } from 'lucide-react'
import { useLayoutEffect, useRef, useState } from 'react'
import { api, type DispersionTask } from '../../api'
import { reportInvalidNumericInput } from '../../components/NumericInput'
import { DispersionCurveDialog } from './DispersionCurveDialog'
import { DispersionMonitor } from './DispersionMonitor'
import { usePreliminaryBand } from '../acquisition/PreliminaryBand'
import { bandSeries, completedBand, interruptedTurn, prepareBandDraft, type CaptureAction } from '../acquisition/captureWorkflow'
import { useCaptureFormFeedback } from '../acquisition/captureConnection'
import { useDispersionTasks } from './useDispersionTasks'
import { useDispersionLines } from './useDispersionLines'
import { DispersionSetup } from './DispersionSetup'
import { dispersionPointOrigin, type Props, statusLabels } from './dispersionView'
import { useSpectroscopySession, type SpectroscopyMode } from '../acquisition/spectroscopySession'
import { SpectroscopyTaskDialog } from '../acquisition/SpectroscopyTaskDialog'
import { captureTaskPresentation, SpectroscopyTaskList } from '../acquisition/SpectroscopyTaskList'
import { SpectroscopyToolButton } from '../../components/SpectroscopyToolButton'
import { useButtonShortcuts } from '../../components/useButtonShortcuts'
import { LegacyViewingDesk } from '../../components/LegacyViewingDesk'
import { captureAngleName, CaptureTurnPages, groupedCaptureTasks } from '../acquisition/CaptureTurnPages'
import { ViewerDialog } from '../spectra/ViewerDialog'
import { ContextMenu, useContextMenu } from '../../components/ContextMenu'

export function DispersionPage({ token, canWrite, canExecute, canReadMethods = true, canExport = false, onToast, actionsTarget, onCaptureChange, onCloseCurve, onViewSpectra, view = 'capture', visible = true }: Props & {
  canExport?: boolean
  actionsTarget?: HTMLElement | null
  onCaptureChange?: (mode: SpectroscopyMode, capture: boolean) => void
  canReadMethods?: boolean
  onCloseCurve?:()=>void
  onViewSpectra?: (group: string, recordId?: string) => void
  view?: 'capture' | 'curve'
  visible?: boolean
}) {
  const confirm = useConfirmation()
  const workspace = useDispersionTasks({ token, canWrite, canExecute, canReadMethods, onToast, view, visible })
  const {
    active, capture, setReview, screen, setScreen, createOpen, setCreateOpen, readFailed, selectedCcd, setSelectedCcd,
    bindMethodId, setBindMethodId, options, setOptions, tasks, methods, busy, setBusy, runningTask, load,
    choose, create, deleteTask, change, control, formalTask, retryStop, series, canContinue, canRetest,
    retest, preliminary
  } = workspace
  const {
    lineActions, lineBar, curveActions, focusRevision, focusPoint, canInspectSaved, exposure, manualLine, setManualLine,
    setLockedPoint, openLineMenu, moveKey, positionMenu, processingOpen, setProcessingOpen, lineSelector
  } = useDispersionLines(workspace, view, token, canWrite, onToast)
  const shortcuts = useRef<HTMLDivElement>(null)
  useButtonShortcuts(shortcuts, visible && (view === 'curve' || screen === 'capture'), view === 'curve' ? lineSelector : undefined)
  const [detailDock, setDetailDock] = useState<HTMLElement | null>(null)
  const [versionsOpen, setVersionsOpen] = useState(false)
  const fileMenu = useContextMenu<null>()
  const createFeedback = useCaptureFormFeedback()
  useLayoutEffect(() => {
    onCaptureChange?.('dispersion', view === 'capture' && screen === 'capture')
  }, [view, screen, onCaptureChange])
  const [curveName, setCurveName] = useState('')
  const [showCurveLines,setShowCurveLines]=useState(true)
  const embedded = useSpectroscopySession('dispersion', runningTask
    ? `色散摄谱任务“${runningTask.name}”尚未结束，请完成或停止后切换摄谱方式。`
    : busy ? '色散摄谱操作尚未完成，请稍后切换摄谱方式。' : null)
  const [bindCalibrationId, setBindCalibrationId] = useState<number | null>(null)
  // 版本号仅在同名曲线内递增，发布时创建的目录引用才可跨名称比较。
  const published = active?.calibrations.filter(item => item.state === 'published' && !item.archived)
    .sort((a, b) => (b.calibration_id ?? 0) - (a.calibration_id ?? 0)) ?? []
  const binding = published.find(item => item.id === bindCalibrationId) ?? published[0]
  const band = usePreliminaryBand(formalTask, canContinue, canWrite)
  const openCreate = async () => {
    try {
      await preliminary.open(screen === 'capture' ? formalTask : null, async () => {
        setBusy(true)
        const fresh = await api.dispersionOptions(token)
        setOptions(fresh)
        return fresh.preliminary_defaults
      })
    } catch (error) {
      onToast(error instanceof Error ? error.message : '读取色散激发条件失败')
      return
    } finally { setBusy(false) }
    if (!curveName) {
      const now = new Date()
      setCurveName(`${now.getFullYear()}${String(now.getMonth()+1).padStart(2,'0')}${String(now.getDate()).padStart(2,'0')}_${String(now.getHours()).padStart(2,'0')}${String(now.getMinutes()).padStart(2,'0')}`)
    }
    createFeedback.clear(); setCreateOpen(true)
  }
  const createTask = async () => {
    if (runningTask) return onToast('当前任务尚未结束，请先完成或停止摄谱')
    if (!canWrite || busy || !curveName.trim()) return
    if (!reportInvalidNumericInput(document.querySelector('.dispersion-setup'))) return
    createFeedback.clear()
    const created = await create(() => api.createDispersionSession(token, preliminary.payload(curveName)),
      '色散任务已创建', error => createFeedback.report(error, '创建色散摄谱失败'))
    if (created) {
      preliminary.reset()
      setCurveName('')
      setCreateOpen(false)
      setScreen('capture')
    }
  }
  const sourceKey = (task: DispersionTask | null) => String(task?.condition.source_sha256 ?? 'native')
  const bandName = (task: DispersionTask) => options?.legacy_sources
    ?.find(source => source.id === Number(task.condition.source_record_id))?.band_name
    ?? (typeof task.condition.band_name === 'string' ? task.condition.band_name : captureAngleName(task))
  const savedBands = tasks.filter(task => task.status === 'completed' && !task.condition.preheat
    && sourceKey(task) === (formalTask ? sourceKey(formalTask) : 'native')
    && bandSeries(task) === series && (!series || task.capture_turn?.turn_index === formalTask?.capture_turn?.turn_index))
    .sort((a, b) => Number(a.condition.source_record_id ?? a.id) - Number(b.condition.source_record_id ?? b.id))
    .map(task => ({ id: task.id, name: bandName(task) || '未命名',
      detail: typeof task.condition.band_name === 'string' && task.capture_turn?.multiple ? `${task.capture_turn.angle_deg}°` : undefined }))
  const turnPages = capture?.capture_turn && <CaptureTurnPages current={capture.capture_turn.turn_index}
    pages={(capture.capture_turns ?? []).map(item => ({ ...item, state: statusLabels[item.status as DispersionTask['status']] ?? item.status }))}
    disabled={busy || Boolean(runningTask)} choose={index => {
      const page = capture.capture_turns?.find(item => item.turn_index === index)
      if (page && !busy && !runningTask) void choose(page.id, false)
    }} />
  const start = async (singleTurn = false) => {
    if (!formalTask || formalTask.condition.preheat || runningTask || retryStop) return
    if (!canRetest && !canContinue && formalTask.status !== 'draft') return
    const prepare = async () => {
      const first = canRetest ? await api.retestDispersionTask(token, formalTask.id)
        : await api.nextDispersionBand(token, formalTask.id, band.name)
      return prepareBandDraft(formalTask, first, singleTurn, id => api.dispersionTask(token, id),
        canRetest ? undefined : band.name, '色散')
    }
    await control({
      action: 'start', target: formalTask, prepare: canRetest || canContinue ? prepare : undefined, onPrepared: band.clear,
      execute(task) {
        const continuous = !singleTurn && Boolean(task.capture_turn?.multiple)
        return api.startDispersionTask(token, task.id, continuous, band.override(task, continuous, canRetest))
      },
      message: () => singleTurn ? '本转角摄谱已开始' : '试样摄谱已开始'
    })
  }
  const apply = async (action: Exclude<CaptureAction, 'start'>) => {
    const target = action === 'preheat' ? formalTask : active
    if (!target || action === 'preheat' && target.condition.preheat) return
    const methods = {
      preheat: api.preheatDispersionTask, pause: api.pauseDispersionTask,
      resume: api.resumeDispersionTask, stop: api.stopDispersionTask
    }
    await control({
      action, target, execute: task => methods[action](token, task.id),
      message: task => action === 'stop' ? task.active_capture_id ? '已发出停止请求' : '采集已停止'
        : action === 'pause' ? '采集已暂停' : action === 'resume' ? '采集已继续' : '预热摄谱已开始'
    })
  }

  const bind = () => {
    if (!binding || bindMethodId === null) return
    const method = methods.find((item) => item.id === bindMethodId)
    return change(
      () =>
        api.bindDispersionCalibration(token, binding.id, bindMethodId, method?.current_version ?? undefined),
      '已登记色散曲线与方法版本的关联，原方法参数保持不变'
    )
  }
  const currentSource = sourceKey(active)
  const curveBands = view === 'curve' ? tasks.filter(task => !task.condition.preheat && sourceKey(task) === currentSource)
    .sort((a,b) => Number(a.condition.source_record_id ?? a.id) - Number(b.condition.source_record_id ?? b.id)) : []
  const bandInput = <label><span>色散谱带名</span>
    {band.input('色散谱带名', busy, canExecute && !runningTask, formalTask ? bandName(formalTask) : '')}
  </label>
  const monitor = <DispersionMonitor detailDock={view === 'curve' ? detailDock : null} focusPoint={focusPoint} lineBar={lineBar}
    focusRevision={focusRevision}
            bandInput={bandInput} onToast={onToast} recordNumber={options?.legacy_sources?.find(source=>source.id===Number(active?.condition.source_record_id))?.band_id??active?.id}
            displayName={active ? bandName(active) || '未命名' : undefined} view={view} exposure={exposure} showSavedSpectrum={canInspectSaved} active={active} start={start} preheat={() => apply('preheat')}
            activeWorkspace={visible && view === 'capture' && screen === 'capture'} formalTask={formalTask} turnPages={turnPages} savedBands={savedBands}
            onShowFormalTask={() => { if (formalTask && !busy && !runningTask) void choose(formalTask.id, false) }}
            recordChoices={(view === 'curve' ? curveBands : tasks.filter(task => !task.condition.preheat)).map(task => ({ value: String(task.id), name: bandName(task) }))}
            recordDisabled={busy || Boolean(runningTask) || Boolean(series && !completedBand(capture))} onRecordChoose={value => {
              if (busy || runningTask) return
              const task = tasks.find(task => String(task.id) === value)
              if (!task) return
              if (series && capture && view === 'capture') setReview({ source: capture.id, id: task.id })
              else void choose(task.id)
            }}
            finish={() => setScreen('tasks')} canFinish={!busy && !runningTask}
            lineEditToolbar={lineActions}
            workflowToolbar={curveActions}
            canStart={!runningTask && !retryStop && Boolean(formalTask && !formalTask.condition.preheat
              && (formalTask.status === 'draft' || canContinue || canRetest))}
            canPreheat={canWrite && !runningTask && Boolean(formalTask && ['draft', 'completed', 'failed', 'stopped'].includes(formalTask.status))}
            canExecute={canExecute && (!runningTask || active?.id === runningTask.id)} pause={() => apply('pause')} resume={() => apply('resume')}
            busy={busy} stop={() => apply('stop')} selectedCcd={selectedCcd} setSelectedCcd={setSelectedCcd}
            manualLine={manualLine} setManualLine={setManualLine}
            token={token} canExport={canExport} setLockedPoint={setLockedPoint}
            />

  const fileActions = <PageFileActions target={actionsTarget}>
        {view === 'curve' && <OpenLegacyFile onBusyChange={setBusy} token={token} purpose="dispersion" label="打开色散文件" disabled={busy || Boolean(runningTask)}
          onSpectral={async result => { await load(); await choose(result.task_id) }} onOpened={async result => {
        await load()
        if (result.task_ids?.[0]) await choose(result.task_ids[0])
      }}/>}
        <button className="secondary-button" onClick={() => void load()} disabled={busy}>
          <RefreshCw size={15} className={busy ? 'spin' : ''} />
          刷新
        </button>
      </PageFileActions>

  if (view === 'capture') return <div ref={shortcuts} className={`${embedded ? 'spectroscopy-mode-content' : 'page-content'} dispersion-page refined-page remaining-page`}
    data-testid="dispersion-page" data-view={view} data-stage={screen} onContextMenuCapture={openLineMenu} onKeyDown={moveKey}>
    {workspace.alertDialog}
    {positionMenu}
    <PageFileActions target={actionsTarget}>
      {screen === 'capture' && canRetest && <button type="button" className="secondary-button" title="按原条件建立独立草稿，保留原记录，不自动激发"
        disabled={busy || Boolean(runningTask) || retryStop} onClick={retest}>同条件重测</button>}
      {screen === 'capture' && !canRetest && formalTask?.status === 'completed' && canWrite && <button type="button" className="secondary-button"
        disabled={busy || Boolean(runningTask)} onClick={openCreate}>新一轮摄谱</button>}
      {screen === 'tasks' && <>
        <button type="button" className="secondary-button" disabled={busy} onClick={() => void load()}><RefreshCw size={15} />刷新</button>
        <button type="button" className="primary-button" disabled={!canWrite || busy || Boolean(runningTask)}
          onClick={openCreate}>新建任务</button>
      </>}
    </PageFileActions>
    <SpectroscopyTaskDialog open={createOpen} title="色散曲线摄谱" busy={busy} feedback={createFeedback} onCancel={() => setCreateOpen(false)}
      actions={<button type="button" className="primary-button" disabled={!canWrite || busy || !curveName.trim()}
        onClick={() => void createTask()}>确定</button>}>
      <DispersionSetup name={curveName} onName={setCurveName} errorField={createFeedback.field} disabled={!canWrite || busy || Boolean(runningTask)}
        {...preliminary.fields} />
    </SpectroscopyTaskDialog>
    {screen === 'tasks' && <SpectroscopyTaskList title="色散摄谱" busy={busy} runningId={runningTask?.id}
      tasks={groupedCaptureTasks(tasks.filter(task => !task.capture_turn?.group || !task.condition.preheat)).map(task => ({ id: task.id, name: task.name,
        ...captureTaskPresentation(task, `${task.layout.name} · ${task.burn_frames_captured}/${task.frame_count} 燃烧帧${task.condition.preheat ? ' · 预热' : ''}`, tasks),
        completed: task.capture_turns?.length ? task.capture_turns.every(turn => turn.status === 'completed') : task.status === 'completed' }))}
      onView={onViewSpectra ? id => {
        const task = tasks.find(item => item.id === id)
        if (!task) return
        const { source_record_id, source_sha256 } = task.condition
        if (source_record_id && source_sha256) {
          onViewSpectra(`raw:${source_sha256}`, `raw:${source_record_id}`)
        } else {
          const turn = task.capture_turn
          onViewSpectra(`dispersion:${turn?.multiple && turn.group ? turn.group : task.id}`)
        }
      } : undefined}
      onDelete={canWrite ? deleteTask : undefined}
      onChoose={id => {
        const task = tasks.find(item => item.id === id)
        if (task && !busy && (!runningTask || runningTask.id === id)) {
          // The first angle may still be a draft. Open the interrupted angle without probing that draft.
          void choose(runningTask?.id ?? interruptedTurn(task)?.id ?? task.id)
        }
      }} />}
    <main className="dispersion-main spectroscopy-capture-page" data-capture-screen hidden={screen !== 'capture'}>{monitor}</main>
  </div>

  if(view === 'curve') {
    const key = currentSource
    const groups=Array.from(new Set(tasks.filter(task=>!task.condition.preheat).map(sourceKey)))
    const fileSelectionDisabled = busy || Boolean(runningTask)
    const fileName = (group: string) => group === 'native' ? '本机色散采集'
      : options?.legacy_sources?.find(source => source.source_sha256 === group)?.source_filename || `WDT 文件 ${groups.indexOf(group) + 1}`
    const hasVersions = Boolean(active?.calibrations.length)
    const openFileMenu = (event: React.MouseEvent) => fileMenu.open(event, null)
    return <div ref={shortcuts} className="dispersion-page legacy-viewing-page" data-testid="dispersion-page" data-view="curve" onContextMenuCapture={openLineMenu} onKeyDown={moveKey}>
      {positionMenu}
      {fileActions}
      {fileMenu.target && <ContextMenu target={fileMenu.target} close={fileMenu.close} label="色散文件菜单" groups={[[
        { label: '色散曲线版本管理', disabled: fileSelectionDisabled || !hasVersions || readFailed,
          hint: readFailed ? '请先重新读取' : !hasVersions ? '当前记录暂无版本' : undefined,
          run: () => { setBindCalibrationId(null); setVersionsOpen(true) } },
        ...(!showCurveLines ? [{ label: '显示色散谱线列表', run: () => setShowCurveLines(true) }] : [])
      ]]} />}
      <LegacyViewingDesk>
        <div className="legacy-view-top" role="toolbar" aria-label="色散谱线操作栏">
          {lineActions}{lineBar}
          {curveActions}
          <span className="legacy-toolbar-separator" aria-hidden="true"/>
          <SpectroscopyToolButton icon="close" label="关闭色散曲线" disabled={!onCloseCurve||busy||Boolean(runningTask)} onClick={onCloseCurve}/>
        </div>
        <div className={`legacy-view-body${showCurveLines?' has-line-rail':''}`}>
          <aside className="legacy-view-rail dispersion-sidebar" aria-label="色散文件" tabIndex={0} onContextMenu={openFileMenu}>
            <header className="dispersion-source" data-source={groups.length ? key : undefined}>
              <h2>色散文件</h2>
              {groups.length > 1 ? <select aria-label="色散数据文件" value={key} disabled={fileSelectionDisabled}
                title={fileName(key)} onChange={event => {
                  const task = tasks.find(item => !item.condition.preheat && sourceKey(item) === event.target.value)
                  if (task) void choose(task.id)
                }}>
                {groups.map(group => <option value={group} key={group}>{fileName(group)}</option>)}
              </select> : <span title={groups.length ? fileName(key) : undefined}>{groups.length ? fileName(key) : '尚无色散文件'}</span>}
            </header>
            {readFailed && <div role="alert">色散数据读取失败 <button disabled={fileSelectionDisabled}
              onClick={() => void load()}>重新读取</button></div>}
            <div className="legacy-view-table-wrap dispersion-task-list"><table className="legacy-view-table"><thead><tr><th className="row-indicator"/><th>谱带名称</th></tr></thead><tbody>
              {curveBands.map(task=><tr key={task.id} aria-selected={active?.id===task.id}><td className="row-indicator">{active?.id===task.id&&<RowSelectionArrow />}</td><td>
                <button disabled={busy || Boolean(runningTask && runningTask.id!==task.id)} onClick={()=>void choose(task.id)} title={bandName(task)}>{bandName(task)}</button></td></tr>)}
            </tbody></table></div><div className="legacy-view-footer">{formatSpectrumTime(
              options?.legacy_sources?.find(source => source.id === Number(active?.condition.source_record_id))?.measure_time
                || active?.updated_at
            ) || '尚未选择谱带'}</div>
          </aside>
          {monitor}
          {showCurveLines && <aside className="legacy-view-rail right spectrum-point-rail" ref={setDetailDock}><header><h2>色散谱线列表</h2><button aria-label="隐藏色散谱线列表" onClick={()=>setShowCurveLines(false)}>×</button></header>
            <div className="legacy-view-table-wrap"><table className="legacy-view-table"><thead><tr><th>谱线 / 波长</th><th>实际点位</th></tr></thead><tbody>
              {active?.lines.map(line=><tr key={line.id} data-line-id={line.id} aria-selected={manualLine===line.id}><td><button onClick={()=>{setManualLine(line.id);setSelectedCcd(line.ccd_index)}}>{line.element} {line.wavelength_nm || "待填波长"}</button></td>
                <td>{line.located_position == null ? '未定位' : (line.located_position + dispersionPointOrigin).toFixed(2)}</td></tr>)}
            </tbody></table></div>
          </aside>}
        </div>
      </LegacyViewingDesk>
      {processingOpen && active && <DispersionCurveDialog key={active.id} active={active} token={token} busy={busy}
        canWrite={canWrite && !runningTask} gapLimits={options?.gap_limits_um ?? [9659,9959]} curves={options?.calibration_versions ?? []} change={change} onClose={() => setProcessingOpen(false)} />}
      {versionsOpen && hasVersions && !readFailed && <ViewerDialog width={600} title="色散曲线版本管理" onClose={() => setVersionsOpen(false)}>
      <ul className="dispersion-version-list dialog-scroll-region" aria-label="色散曲线版本" tabIndex={0}>
        {active?.calibrations.map((calibration) => (
          <li key={calibration.id}>
            <span>
              {calibration.display_name || calibration.name} · v{calibration.version} ·{' '}
              {calibration.archived ? '已归档' : { draft: '草稿', published: '已发布', superseded: '已被替代' }[calibration.state]}
            </span>
            <button
              className="secondary-button"
              disabled={!canWrite || busy}
              onClick={() => {
                const name = window.prompt('色散曲线显示名称', calibration.display_name || calibration.name)
                if (name)
                  void change(
                    () => api.manageDispersionCalibration(token, calibration.id, 'rename', name),
                    '名称已更新'
                  )
              }}
            >
              重命名
            </button>
            <button
              className="secondary-button"
              disabled={!canWrite || busy}
              onClick={() =>
                void change(
                  () =>
                    api.manageDispersionCalibration(
                      token,
                      calibration.id,
                      calibration.archived ? 'restore' : 'archive'
                    ),
                  '归档状态已更新'
                )
              }
            >
              {calibration.archived ? '恢复' : '归档'}
            </button>
            {calibration.state === 'draft' && (
              <button
                className="secondary-button"
                disabled={!canWrite || busy}
                onClick={async () => {
                  if (await confirm({
                    title: '删除色散曲线草稿',
                    message: '删除此未发布色散曲线草稿？',
                    confirmLabel: '删除',
                  }))
                    void change(() => api.manageDispersionCalibration(token, calibration.id, 'delete'), '草稿已删除')
                }}
              >
                删除草稿
              </button>
            )}
          </li>
        ))}
      </ul>
      {binding && <div className="dispersion-bind">
        <label className="field"><span>色散曲线版本</span>
          <select aria-label="绑定色散曲线版本" value={binding.id} onChange={event => setBindCalibrationId(Number(event.target.value))}>
            {published.map(item => <option key={item.id} value={item.id}>{item.display_name || item.name} · v{item.version}</option>)}
          </select>
        </label>
        <label className="field"><span>绑定已发布方法版本</span>
        <select aria-label="绑定已发布方法版本" value={bindMethodId ?? ''} onChange={event => setBindMethodId(Number(event.target.value))}>
          {methods.map(method => <option key={method.id} value={method.id}>{method.name} · v{method.current_version}</option>)}
        </select></label><button disabled={!canWrite || busy || bindMethodId === null} onClick={() => void bind()}>绑定修订</button></div>}
      </ViewerDialog>}

    </div>
  }

  return null
}
