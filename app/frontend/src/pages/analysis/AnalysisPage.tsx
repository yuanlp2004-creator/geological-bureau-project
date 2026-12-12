import { runPageAction } from '../../layout/runPageAction'
import { OpenLegacyFile } from '../../components/OpenLegacyFile'
import { calculationProfileLabel } from '../../components/calculationProfile'
import {
  BarChart3,
  Play,
  ShieldAlert,
  StepForward,
  X,
} from 'lucide-react'
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { api, ApiError, savePdfFile, type AnalysisCurveSnapshot, type AnalysisRun } from '../../api'
import { reportInvalidNumericInput } from '../../components/NumericInput'
import { PreviewFrame } from '../../components/PreviewFrame'
import type { AnalysisSampleNumber } from '../../api/analysis'
import { AnalysisCurves } from './AnalysisCurves'
import { currentCurveFit, curveQcIsCurrent, hasCurrentMergedResults, nextReviewLine, qcGroupBlocksPublishing } from './standardCurveModel'
import { AnalysisCalculationDialog } from './AnalysisCalculationDialog'
import { AnalysisIntervention } from './AnalysisIntervention'
import { AnalysisQuality } from './AnalysisQuality'
import { AnalysisRawResults } from './AnalysisRawResults'
import { IntensityOutput } from './IntensityOutput'
import { AnalysisSpectrum } from './AnalysisSpectrum'
import { AnalysisDesk } from './AnalysisDesk'
import { ViewerDialog } from '../spectra/ViewerDialog'
import { AnalysisSamples } from './AnalysisSamples'
import { AnalysisStandards } from './AnalysisStandards'
import { active, AnalysisView, Props, statusLabels } from './analysisView'
import { useWorkbenchVisit } from '../../stores/workbenchStore'
import { availableId, restoreAnalysisSelection } from '../../stores/workbenchRestore'
import { useAnalysisOptions } from './useAnalysisOptions'
import { AnalysisSetup, useAnalysisSetup } from './AnalysisSetup'
import { useAnalysisRunActions } from './useAnalysisRunActions'

export function AnalysisPage(props: Props) {
  return <AnalysisWorkspace key={JSON.stringify([props.token, props.userId, props.permissionsKey, props.methodVersionId])} {...props} />
}

function AnalysisWorkspace({
  token,
  userId,
  permissionsKey,
  methodVersionId,
  initialView,
  explicitInitialView,
  navigationId,
  onViewChange,
  canExecute,
  canIntervene,
  canQuality,
  canCurve,
  canPrint,
  canSaveMethod = false,
  information,
  onCurrentRunChange,
  onToast
}: Props) {
  const { data: options, error: optionsError, loadOptions, saveOutputDefaults } = useAnalysisOptions(token)
  const [runs, setRuns] = useState<AnalysisRun[]>([])
  const [selected, setSelected] = useState<AnalysisRun | null>(null)
  useEffect(() => { if (selected) onCurrentRunChange?.(selected) }, [selected, onCurrentRunChange])
  const [viewByRun, setViewByRun] = useState<Record<number, AnalysisView>>({})
  const [lineByRun, setLineByRun] = useState<Record<number, string>>({})
  const [adjustments, setAdjustments] = useState<Record<string, number>>({})
  const [preview, setPreview] = useState<{ title: string; html: string } | null>(null)
  const [railCollapsed, setRailCollapsed] = useState(false)
  const [manager, setManager] = useState<'setup' | 'review' | null>(null)
  const [spectrumRevision, setSpectrumRevision] = useState(0)
  const visit = useWorkbenchVisit('analysis', { userId, permissionsKey, methodVersionId }, token)
  const [loadedVisit, setLoadedVisit] = useState<typeof visit | null>(null)
  const externalView = useRef<AnalysisView | undefined>(undefined)
  useLayoutEffect(() => {
    externalView.current = explicitInitialView ? initialView : undefined
    if (loadedVisit !== visit || !externalView.current) return
    setManager('review')
    if (selected) setViewByRun(current => ({ ...current, [selected.id]: initialView }))
  }, [initialView, explicitInitialView, navigationId, visit])

  const updateRun = useCallback((next: AnalysisRun) => {
    setSelected(next)
    setRuns(current => current.some(item => item.id === next.id)
      ? current.map(item => item.id === next.id ? next : item)
      : [next, ...current])
  }, [])
  const {
    busy, setBusy, paused, setPaused, pause, calculationRunId, setCalculationRunId,
    adjustedPosition, setAdjustedPosition, reason, setReason,
    ticket, invalidate, hasPendingOperation, update, mutate, act, intervene, observationReady,
  } = useAnalysisRunActions({
    token, visit, selected, canExecute, canIntervene, canQuality, loadOptions, onRunChange: updateRun, setManager, onToast,
  })
  const setup = useAnalysisSetup({
    token, options, loadOptions, busy, setBusy, canExecute, ticket, mutate, onToast,
    onCreated: () => { setManager(null); setPaused(false) },
    onOpenSetup: () => setManager('setup'),
  })

  const load = useCallback(async () => {
    const current = ticket()
    const request = visit.beginLoad()
    const valid = () => current() && request.valid()
    setBusy(true)
    try {
      const nextRuns = await api.analysisRuns(token)
      if (!valid()) return
      const runIds = nextRuns.map(run => run.id)
      let id = availableId(runIds, request.peek()?.selectedRunId)
      let detail: AnalysisRun | null = null
      while (id !== undefined) {
        try {
          detail = await api.analysisRun(token, id)
          break
        } catch (error) {
          if (!valid()) return
          if (!(error instanceof ApiError) || error.status !== 404) throw error
          runIds.splice(runIds.indexOf(id), 1)
          id = runIds[0]
        }
      }
      if (!valid()) return
      const snapshot = request.consume()
      const restored = restoreAnalysisSelection(snapshot, runIds, detail, externalView.current)
      setRuns(nextRuns.filter(run => runIds.includes(run.id)))
      setSpectrumRevision(value => value + 1)
      if (detail) update(detail)
      else setSelected(null)
      if (snapshot || externalView.current) setManager(restored.manager)
      setRailCollapsed(restored.railCollapsed)
      setViewByRun(restored.viewByRun)
      setLineByRun(restored.lineByRun)
      setLoadedVisit(visit)
    } catch (error) {
      if (valid()) onToast(error instanceof Error ? error.message : '无法读取分析数据')
    } finally {
      if (valid()) setBusy(false)
    }
  }, [onToast, ticket, token, update, visit])

  useEffect(() => {
    void load()
  }, [load])

  const choose = async (run: AnalysisRun) => {
    if (busy || hasPendingOperation()) return
    invalidate()
    setSelected(run)
    setPaused(false)
    setPreview(null)
    setBusy(false)
    const valid = ticket()
    return runPageAction(onToast, '无法读取分析批次', () => api.analysisRun(token, run.id), update, { isCurrent: valid })
  }

  const qualityDecision = (
    group: NonNullable<AnalysisRun['quality']['latest_snapshot']>['groups'][number],
    action: 'accept' | 'exclude' | 'restore',
    lineResultId: number | null,
    reason: string
  ) => {
    if (!selected || !canQuality) return onToast('当前账户没有重复质控权限')
    void mutate(
      () =>
        api.decideAnalysisQuality(token, selected.id, {
          acquisition_task_id: group.acquisition_task_id,
          sample_group_position: group.sample_group_position,
          qc_snapshot_id: action === 'accept' ? selected.quality.latest_snapshot?.id : undefined,
          line_id: group.line_id,
          action,
          line_result_id: lineResultId,
          reason
        }),
      action === 'accept'
        ? '质控提示已接受并保留审计记录'
        : action === 'exclude'
          ? '该重复已剔除并重新统计'
          : '该重复已恢复并重新统计'
    )
  }

  const curveAction = (
    lineId: string,
    payload: Record<string, unknown>,
    success: string,
    afterSuccess?: () => void
  ) => {
    if (!selected || !canCurve) return onToast('当前账户没有曲线调整权限')
    if (payload.action === 'adjust' && !reportInvalidNumericInput(document.querySelector('.analysis-matrix')))
      return onToast('请先修正标准点数值')
    void mutate(() => api.analysisCurveAction(token, selected.id, lineId, payload), success).then((saved) => {
      if (saved) afterSuccess?.()
    })
  }

  const previewRequest = useRef(0)
  const showPreview = async (snapshot: AnalysisCurveSnapshot, mode: 'image' | 'text') => {
    if (!selected) return
    const current = ticket(),
      request = ++previewRequest.current
    const valid = () => current() && request === previewRequest.current
    return runPageAction(onToast, '无法生成曲线预览',
      () => api.analysisCurvePreview(token, selected.id, snapshot.id, mode),
      html => {
        setPreview({ title: `${snapshot.line_id} · ${mode === 'image' ? '图像' : '文本'}预览`, html })
      }, { setBusy, isCurrent: valid })
  }

  const printCurve = async (snapshot: AnalysisCurveSnapshot, mode: 'image' | 'text') => {
    if (!selected || !canPrint) return onToast('当前账户没有曲线打印权限')
    const valid = ticket()
    setBusy(true)
    try {
      const result = await api.printAnalysisCurve(token, selected.id, snapshot.id, mode)
      if (!valid()) return
      const path = await savePdfFile(result.blob, `analysis-${selected.id}-curve-${snapshot.id}-${mode}.pdf`)
      if (!valid()) return
      const next = await api.analysisRun(token, selected.id)
      if (!valid()) return
      update(next)
      onToast(path ? `打印快照 #${result.jobId} 已保存至 ${path}` : `打印快照 #${result.jobId} 已生成，文件保存已取消`)
    } catch (error) {
      if (valid()) onToast(error instanceof Error ? error.message : '曲线打印失败')
    } finally {
      if (valid()) setBusy(false)
    }
  }

  const checkpoint = selected?.checkpoint?.status === 'pending' ? selected.checkpoint : null
  const chart = checkpoint?.spectrum_window ?? []
  const maxValue = Math.max(1, ...chart.map((point) => point.value))
  const minPoint = chart[0]?.point_index ?? 0
  const span = Math.max(1, (chart[chart.length - 1]?.point_index ?? minPoint + 1) - minPoint)
  const requestedView = selected ? (viewByRun[selected.id] ?? (selected.status === 'completed' && initialView === 'raw' ? 'curve' : initialView)) : initialView
  const currentView = requestedView === 'quality' ? 'curve' : requestedView
  const showRawOptions = Boolean(selected && manager === 'review' && currentView === 'raw')
  const reviewNeedsOptions = manager === 'review' && (showRawOptions || !runs.length)
  const requestOptions = useCallback(() => { void loadOptions().catch(() => {}) }, [loadOptions])
  const refreshOptions = useCallback(() => { void loadOptions('refresh').catch(() => {}) }, [loadOptions])
  useEffect(() => {
    if (loadedVisit === visit && (manager === 'setup' || reviewNeedsOptions)) refreshOptions()
  }, [loadedVisit, manager, refreshOptions, reviewNeedsOptions, visit])
  const optionsStatus = optionsError
    ? <div className="auth-error" role="alert">
        <span>无法读取分析选项。{optionsError}</span>
        <button type="button" className="secondary-button" onClick={refreshOptions}>重新读取分析选项</button>
      </div>
    : !options && <p role="status">正在读取分析选项…</p>
  const curveLine = selected?.curves.lines.find((item) => item.line_id === lineByRun[selected.id]) ?? selected?.curves.lines[0]
  const curveLineId = curveLine?.line_id
  useLayoutEffect(() => {
    if (loadedVisit !== visit) return
    const lines = { ...lineByRun }
    if (selected) {
      if (curveLineId) lines[selected.id] = curveLineId
      else delete lines[selected.id]
    }
    visit.save({ selectedRunId: selected?.id ?? null, manager, railCollapsed, viewByRun, lineByRun: lines })
  }, [visit, loadedVisit, selected, manager, railCollapsed, viewByRun, lineByRun, curveLineId])
  const activeSnapshot = curveLine?.snapshots.find((item) => item.id === curveLine.active_curve_snapshot_id)
  const shownSnapshot = curveLine?.snapshots[curveLine.snapshots.length - 1] ?? activeSnapshot
  const standardCurveView = manager === 'review' && currentView === 'curve' && Boolean(curveLine)
  const qcGroups =
    selected?.quality.latest_snapshot?.groups.filter((group) => !curveLineId || group.line_id === curveLineId) ?? []
  const pendingReviewCount = qcGroups.filter(qcGroupBlocksPublishing).length

  const lineIndex = selected?.curves.lines.findIndex((line) => line.line_id === curveLine?.line_id) ?? -1
  const fit = curveLine && currentCurveFit(curveLine, selected?.quality.latest_snapshot?.id)
  const lineSaved = Boolean(fit && fit.id === curveLine?.active_curve_snapshot_id)
  const changeView = (view: AnalysisView) => {
    if (!selected) return
    setViewByRun((current) => ({ ...current, [selected.id]: view }))
    onViewChange(view)
  }
  const nextLineDisabled = busy || !selected || !fit?.publishable || pendingReviewCount > 0 ||
    (!canCurve && (!lineSaved || (!nextReviewLine(selected, lineIndex) && !hasCurrentMergedResults(selected))))
  const nextLine = async () => {
    if (!selected || !curveLine || !fit || nextLineDisabled) return
    let confirmed = selected
    if (!lineSaved) {
      const saved = await mutate(async () => {
        confirmed = await api.publishAnalysisCurve(token, selected.id, curveLine.line_id, fit.id, '下一谱线：确认本线拟合结果')
        return confirmed
      }, '')
      if (!saved) return
    }
    const next = nextReviewLine(confirmed, lineIndex)
    if (next) {
      setLineByRun((current) => ({ ...current, [selected.id]: next.line_id }))
      changeView('curve')
    } else {
      if (!hasCurrentMergedResults(confirmed) && !await mutate(() =>
        api.mergeAnalysisResults(token, selected.id, '逐线复核完成，合并保存样品结果'), '样品结果已保存')) return
      changeView('samples')
    }
  }

  const saveSampleNames = async (ids: number[], numbering: AnalysisSampleNumber[] | null) => {
    if (!selected || !canExecute || busy || active.has(selected.status)) return false
    return mutate(() => api.createAnalysisRun(token, {
      name: selected.name, acquisition_sample_ids: ids,
      method_version_id: selected.method_version_id, calculation_profile: selected.calculation_profile,
      slow_mode: selected.slow_mode, intervention_timeout_seconds: selected.intervention_timeout_seconds,
      ...(numbering ? { sample_numbering: numbering } : { sample_names: ids.map(() => '') })
    }), numbering ? '当前分析副本的样品编号已保存' : '当前分析副本的样品编号已清除')
  }

  const reviewTitle = standardCurveView ? '标准曲线' : currentView === 'samples' ? '样品结果' : '分析结果与复核'
  const managerContent = manager && (
      <div className={`analysis-manager${standardCurveView ? ' standard-curve-manager' : ''}`} data-mode={manager}>
      <div className={`analysis-layout task-columns ${railCollapsed ? 'rail-hidden' : ''}`}>
        <aside className="surface analysis-sidebar">
          <div className="surface-heading">
            <div>
              <h2>分析批次 <span className="analysis-count">{runs.length}</span></h2>
            </div>
          </div>
          <div className="analysis-run-list">
            {runs.map((run) => (
              <button key={run.id} disabled={busy} className={selected?.id === run.id ? 'active' : ''} onClick={() => void choose(run)}>
                <strong>{run.name}</strong>
                <span>
                  {statusLabels[run.status]} · {run.samples.length} 样品
                </span>
                <small><span title={run.calculation_profile}>{calculationProfileLabel(run.calculation_profile)}</span></small>
              </button>
            ))}
          </div>
          {selected && <>
              {currentView !== 'raw' && selected.curves.lines.length > 0 && (
                <div className="analysis-line-nav">
                  <span>分析谱线 <small>{selected.curves.lines.length}</small></span>
                  {selected.curves.lines.map((line) => (
                    <button
                      disabled={busy}
                      key={line.line_id}
                      className={curveLine?.line_id === line.line_id ? 'active' : ''}
                      onClick={() => setLineByRun((current) => ({ ...current, [selected.id]: line.line_id }))}
                    >
                      <strong>{line.element}</strong>
                      <small>{line.wavelength_nm.toFixed(3)} nm</small>
                      {line.active_curve_snapshot_id && <i>已有曲线</i>}
                    </button>
                  ))}
                </div>
              )}
          </>}
        </aside>
        <div className="analysis-main">

          <AnalysisSetup setup={setup} options={options} optionsStatus={optionsStatus} hasRuns={Boolean(runs.length)}
            runId={selected?.id} busy={busy} canExecute={canExecute}
            refreshOnOpen={manager === 'review' && !showRawOptions} refreshOptions={refreshOptions} />
          {selected && (
            <section className="surface analysis-detail">
              {selected.curves.lines.some(
                (line) =>
                  line.active_curve_snapshot_id &&
                  !curveQcIsCurrent(line.snapshots.find((snapshot) => snapshot.id === line.active_curve_snapshot_id),
                    selected.quality.latest_snapshot?.id)
              ) && <div className="auth-error">质控已变化，请重新拟合，再按“下一谱线”确认结果。</div>}
              <div className="analysis-status-row">
                <div>
                  <h2>{selected.name}</h2>
                  <span className={`analysis-status ${selected.status}`}>{statusLabels[selected.status]}</span>
                  <p>
                    {selected.method_name} v{selected.method_version} · <span title={selected.calculation_profile}>{calculationProfileLabel(selected.calculation_profile)}</span>
                  </p>
                </div>
                <div className="analysis-actions">
                  {selected.status === 'draft' && (
                    <button className="primary-button" onClick={() => setManager(null)} disabled={busy || !canExecute}>
                      <Play size={16} aria-hidden="true" />
                      返回谱图校线
                    </button>
                  )}
                  {selected.status === 'running' && (
                    <button className="primary-button" onClick={() => void act('step')} disabled={busy || !canExecute}>
                      <StepForward size={15} />
                      推进一条谱线
                    </button>
                  )}
                  {canExecute && active.has(selected.status) && (
                    <button className="secondary-button danger" onClick={() => void act('cancel')}>
                      <X size={16} aria-hidden="true" />
                      取消
                    </button>
                  )}
                </div>
              </div>
              {selected.failure_code && (
                <div className="analysis-failure">
                  <ShieldAlert size={17} />
                  <div>
                    <strong>{selected.failure_code}</strong>
                    <span>{selected.failure_message}</span>
                  </div>
                </div>
              )}
              {checkpoint && (
                <AnalysisIntervention
                  checkpoint={checkpoint}
                  chart={chart}
                  minPoint={minPoint}
                  span={span}
                  maxValue={maxValue}
                  adjustedPosition={adjustedPosition}
                  setAdjustedPosition={setAdjustedPosition}
                  reason={reason}
                  setReason={setReason}
                  intervene={intervene}
                  busy={busy}
                  canIntervene={canIntervene}
                />
              )}
              {currentView === 'raw' && (
                <div className="analysis-measurement-content">
                <AnalysisSpectrum key={selected.id} token={token} run={selected} canSaveMethod={canSaveMethod} onToast={onToast} preferences={options?.preferences} />
                {options?.preferences?.log_analysis && selected.messages.length>0 && <p role="status">{selected.messages[selected.messages.length-1]?.message}</p>}
                <AnalysisRawResults
                  selected={selected}
                />
                {optionsStatus}
                {selected.status==='completed' && options && <IntensityOutput key={selected.id} token={token} runId={selected.id} defaults={options.intensity_output_defaults}
                  canPrint={canPrint} canSaveMethod={canSaveMethod} canExecute={canExecute} onToast={onToast}/>}
                </div>
              )}
              <div className={`analysis-review-layout ${currentView === 'raw' ? 'measurement-view' : ''}`}>
                <div className="analysis-review-content">
              {currentView === 'curve' && curveLine && (
                <AnalysisCurves
                  curveLine={curveLine}
                  canCurve={canCurve}
                  curveAction={curveAction}
                  busy={busy}
                  selected={selected}
                  mutate={mutate}
                  token={token}
                  shownSnapshot={shownSnapshot}
                  showPreview={showPreview}
                  canPrint={canPrint}
                  printCurve={printCurve}
                  selectLine={(lineId) => setLineByRun((current) => ({ ...current, [selected.id]: lineId }))}
                  onEditStandards={() => changeView('standards')}
                  repeatability={pendingReviewCount || qcGroups.some(group => group.repeat_count > 1)
                    ? { pending: pendingReviewCount } : undefined}
                  next={{ disabled: nextLineDisabled, action: () => void nextLine() }}
                />
              )}
              {currentView === 'standards' && curveLine && (
                <AnalysisStandards
                  curveLine={curveLine}
                  selected={selected}
                  setAdjustments={setAdjustments}
                  adjustments={adjustments}
                  busy={busy}
                  canCurve={canCurve}
                  curveAction={curveAction}
                />
              )}
              {currentView === 'samples' && curveLine && (
                <AnalysisSamples
                  busy={busy}
                  canCurve={canCurve}
                  selected={selected}
                  mutate={mutate}
                  token={token}
                  curveLine={curveLine}
                />
              )}
                </div>
                <aside className="analysis-review-qc" aria-label="当前谱线复核">
              {currentView !== 'raw' && (
                <AnalysisQuality
                  selected={selected}
                  busy={busy}
                  canQuality={canQuality}
                  mutate={mutate}
                  token={token}
                  qcGroups={qcGroups}
                  qualityDecision={qualityDecision}
                />
              )}

                </aside>
              </div>
              {selected.status === 'completed' && currentView !== 'samples' && !standardCurveView && curveLine && <div className="analysis-progress-actions">
                <button type="button" className="secondary-button" disabled={busy} onClick={() => changeView('curve')}>查看标准曲线</button>
                <button className="secondary-button" disabled={busy || lineIndex <= 0}
                  onClick={() => { setLineByRun((current) => ({ ...current, [selected.id]: selected.curves.lines[lineIndex - 1].line_id })); changeView('curve') }}>上一条谱线</button>
                <button className="primary-button" disabled={nextLineDisabled}
                  onClick={() => void nextLine()}>下一谱线</button>
              </div>}

            </section>
          )}

        </div>
      </div>
      </div>
  )

  return (
    <div className={`page-content analysis-page refined-page remaining-page analysis-workbench analysis-legacy-page${!selected ? ' analysis-preparing' : ''}${!runs.length ? ' analysis-no-batches' : ''}${manager === 'review' ? ' analysis-review-open' : ''}`} data-navigation-view={currentView}>
      <section className="analysis-hero">
        <div className="analysis-title"><span className="analysis-title-icon"><BarChart3 className="page-title-glyph" size={22} strokeWidth={1.75} aria-hidden="true" /></span><div><h1>样品分析</h1></div></div>
        <div className="analysis-header-actions file-actions">
          <OpenLegacyFile onBusyChange={setBusy} token={token} purpose="analysis" label="打开样品文件" disabled={busy || active.has(selected?.status ?? '')} onOpened={setup.openLegacy}/><select aria-label="选择分析批次" value={selected?.id ?? ''} disabled={busy || active.has(selected?.status ?? '')} onChange={event => { const run = runs.find(item => item.id === Number(event.target.value)); if (run) void choose(run) }}>
            <option value="">选择分析批次</option>{runs.map(run => <option key={run.id} value={run.id}>{run.name} · {statusLabels[run.status]}</option>)}
          </select></div>
      </section>
      <AnalysisDesk key={selected?.id ?? 'empty'} token={token} run={selected} canSaveMethod={canSaveMethod} canPrint={canPrint} canExecute={canExecute}
        information={information}
        revision={spectrumRevision}
        sampleSources={options?.samples}
        sampleNamesOptionsStatus={!options && optionsStatus} onRequestSampleNames={requestOptions}
        repeatDefaults={options?.method_versions.find(method => method.method_version_id === selected?.method_version_id)?.repeat_defaults}
        onSaveSampleNames={saveSampleNames} onShowRail={() => setRailCollapsed(false)}
        onReview={() => { changeView(selected?.status === 'completed' ? 'curve' : 'raw'); setManager('review') }}
        busy={busy} paused={paused} railCollapsed={railCollapsed} followSample={options?.preferences?.look_band} onHideRail={() => setRailCollapsed(true)}
        onToast={onToast} onPrepare={() => setManager('setup')}
        onStart={calibration => { if (checkpoint) { changeView('raw'); setManager('review') } else void act(selected?.status === 'draft' ? 'start' : 'step', calibration) }}
        onPause={pause} onObservationReady={observationReady}
        onClose={async () => {
          const valid = ticket()
          if (selected && active.has(selected.status) && !await act('cancel')) return
          if (!valid()) return
          invalidate()
          setSelected(null)
          setPreview(null)
          setPaused(false)
          setBusy(false)
        }} />
      {manager === 'setup' && (
        <ViewerDialog title="分析设置" onClose={() => setManager(null)}>{managerContent}</ViewerDialog>
      )}
      {manager === 'review' && (
        <section className="analysis-inline-review" aria-labelledby="analysis-review-title">
          <header className="analysis-inline-review-header">
            <h2 id="analysis-review-title">{reviewTitle}</h2>
            <button type="button" className="secondary-button" onClick={() => setManager(null)}>关闭</button>
          </header>
          {managerContent}
        </section>
      )}
      {selected?.id === calculationRunId && selected.status === 'completed' && !busy && (
        <AnalysisCalculationDialog
          key={selected.id} token={token} runId={selected.id} runName={selected.name} defaults={options?.intensity_output_defaults}
          canPrint={canPrint} canSaveMethod={canSaveMethod} canExecute={canExecute}
          onClose={() => setCalculationRunId(null)}
          onDefaultsSaved={saveOutputDefaults}
          onConfirm={() => {
            setCalculationRunId(null)
            changeView('curve')
            setManager('review')
          }}
        />
      )}
      {preview && (
        <ViewerDialog title={preview.title} onClose={() => setPreview(null)}>
          <PreviewFrame className="standard-curve-preview" title={preview.title} srcDoc={preview.html} />
        </ViewerDialog>
      )}
    </div>
  )
}
