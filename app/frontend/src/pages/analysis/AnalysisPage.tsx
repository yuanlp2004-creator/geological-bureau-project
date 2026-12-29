import { runPageAction } from '../../layout/runPageAction'
import { OpenLegacyFile } from '../../components/OpenLegacyFile'
import { calculationProfileLabel } from '../../components/calculationProfile'
import {
  BarChart3,
  ListChecks,
  ShieldAlert,
} from 'lucide-react'
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { api, ApiError, savePdfFile, type AnalysisCurveSnapshot, type AnalysisRun } from '../../api'
import { reportInvalidNumericInput } from '../../components/NumericInput'
import { PreviewFrame } from '../../components/PreviewFrame'
import type { AnalysisSampleNumber } from '../../api/analysis'
import { AnalysisCurves } from './AnalysisCurves'
import { currentCurveFit, curveQcIsCurrent, hasCurrentMergedResults, nextReviewLine, qcGroupBlocksPublishing, qcGroupReviewed } from './standardCurveModel'
import { AnalysisReportDialog } from './AnalysisReportDialog'
import { AnalysisCalculationDialog } from './AnalysisCalculationDialog'
import { AnalysisSpectralNotices, spectralNotices } from './AnalysisSpectralNotices'
import { AnalysisQuality } from './AnalysisQuality'
import { AnalysisRawResults } from './AnalysisRawResults'
import { IntensityOutput } from './IntensityOutput'
import { AnalysisSpectrum } from './AnalysisSpectrum'
import type { ManageSamples } from '../../components/useSampleManagement'
import { AnalysisDesk } from './AnalysisDesk'
import { ViewerDialog } from '../spectra/ViewerDialog'
import { AnalysisSamples } from './AnalysisSamples'
import { AnalysisStandards } from './AnalysisStandards'
import { active, AnalysisView, Props, statusLabels } from './analysisView'
import { useWorkbenchVisit } from '../../stores/workbenchStore'
import { restoreAnalysisSelection } from '../../stores/workbenchRestore'
import { useAnalysisOptions } from './useAnalysisOptions'
import { AnalysisSetup, useAnalysisSetup } from './AnalysisSetup'
import { useAnalysisRunActions } from './useAnalysisRunActions'
import { standardCurveLineLabel } from './StandardCurveWorkspace'

function canReview(run: AnalysisRun | null) {
  return Boolean(run && run.status !== 'draft' && !active.has(run.status)
    && (run.status === 'completed' || run.status === 'failed' || run.line_results.length || run.failure_code || run.failure_message))
}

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
  canManageSamples,
  canReadConcentrations,
  canIntervene,
  canQuality,
  canCurve,
  canPrint,
  canReadReports,
  canWriteReports,
  canExportReports,
  canReadMethods,
  canSaveMethod = false,
  information,
  onCurrentRunChange,
  onToast
}: Props) {
  const { data: options, error: optionsError, loadOptions, saveOutputDefaults } = useAnalysisOptions(token)
  const [runs, setRuns] = useState<Pick<AnalysisRun, 'id' | 'name' | 'status'>[]>([])
  const [beforeRunId, setBeforeRunId] = useState<number>()
  const [switchingRun, setSwitchingRun] = useState(false)
  const [runsError, setRunsError] = useState<string | null>(null)
  const [selected, setSelected] = useState<AnalysisRun | null>(null)
  const notices = spectralNotices(selected?.messages ?? [])
  useEffect(() => { if (selected) onCurrentRunChange?.(selected) }, [selected, onCurrentRunChange])
  const [viewByRun, setViewByRun] = useState<Record<number, AnalysisView>>({})
  const [lineByRun, setLineByRun] = useState<Record<number, string>>({})
  const [adjustments, setAdjustments] = useState<Record<string, number>>({})
  const [preview, setPreview] = useState<{ title: string; html: string } | null>(null)
  const [railCollapsed, setRailCollapsed] = useState(false)
  const [requestedManager, setManager] = useState<'setup' | 'review' | null>(null)
  const manager = requestedManager === 'review' && !canReview(selected) ? null : requestedManager
  const [checkingLine, setCheckingLine] = useState<string | null>(null)
  const attemptedInitialFits = useRef(new Set<string>())
  const [pendingInitialFit, setPendingInitialFit] = useState<string | null>(null)
  const [initialFitErrors, setInitialFitErrors] = useState<Record<string, string>>({})
  const [output, setOutput] = useState<'history' | 'report' | null>(null)
  const [spectrumRevision, setSpectrumRevision] = useState(0)
  const visit = useWorkbenchVisit('analysis', { userId, permissionsKey, methodVersionId }, token)
  const [loadedVisit, setLoadedVisit] = useState<typeof visit | null>(null)
  const externalView = useRef<AnalysisView | undefined>(undefined)
  useLayoutEffect(() => {
    externalView.current = explicitInitialView ? initialView : undefined
    if (loadedVisit !== visit || !externalView.current) return
    setManager(selected ? 'review' : 'setup')
    if (selected) setViewByRun(current => ({ ...current, [selected.id]: initialView }))
  }, [initialView, explicitInitialView, navigationId, visit])

  const updateRun = useCallback((next: AnalysisRun) => {
    setSelected(next)
    const summary = { id: next.id, name: next.name, status: next.status }
    setRuns(current => current.some(item => item.id === next.id)
      ? current.map(item => item.id === next.id ? summary : item)
      : [summary, ...current].sort((a, b) => b.id - a.id))
  }, [])
  const {
    busy: actionBusy, setBusy, paused, setPaused, pause, calculationRunId, setCalculationRunId,
    adjustedPosition, setAdjustedPosition,
    ticket, invalidate, hasPendingOperation, update, mutate, act, observationReady, readObservation,
  } = useAnalysisRunActions({
    token, visit, selected, canExecute, canIntervene, canQuality, loadOptions, onRunChange: updateRun, setManager, onToast,
  })
  const [intensityBusy, setIntensityBusy] = useState(false)
  const busy = actionBusy || intensityBusy
  const setup = useAnalysisSetup({
    token, options, loadOptions, busy, canExecute, ticket, mutate, onToast,
    currentMethodVersionId: methodVersionId,
    onCreated: () => { setManager(null); setPaused(false); onViewChange('raw') },
    onOpenSetup: () => setManager('setup'),
  })

  const { restoreDraft } = setup
  const load = useCallback(async () => {
    const current = ticket()
    const request = visit.beginLoad()
    const valid = () => current() && request.valid()
    setRunsError(null)
    setSwitchingRun(false)
    setBusy(true)
    try {
      const nextRuns = await api.analysisRunSummaries(token)
      if (!valid()) return
      const runIds = nextRuns.map(run => run.id)
      // 离开页面前选中的旧批次可能不在首页。按 ID 单取详情，不能用它推进分页游标。
      const restoredId = request.peek()?.selectedRunId
      if (restoredId && !runIds.includes(restoredId)) runIds.push(restoredId)
      let id: number | undefined = restoredId ?? runIds[0]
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
      restoreDraft(snapshot?.picker)
      const restored = restoreAnalysisSelection(snapshot, runIds, detail, externalView.current)
      setRuns(nextRuns.filter(run => runIds.includes(run.id)))
      setBeforeRunId(nextRuns.length === 50 ? nextRuns[nextRuns.length - 1].id : undefined)
      setSpectrumRevision(value => value + 1)
      if (detail) update(detail)
      else setSelected(null)
      if (snapshot || externalView.current) {
        setManager(!detail && restored.manager === 'review' ? 'setup' : restored.manager)
      }
      setRailCollapsed(restored.railCollapsed)
      setViewByRun(restored.viewByRun)
      setLineByRun(restored.lineByRun)
      setLoadedVisit(visit)
    } catch (error) {
      if (valid()) setRunsError(error instanceof Error ? error.message : '请求失败')
    } finally {
      if (valid()) setBusy(false)
    }
  }, [ticket, token, update, visit, restoreDraft])

  useEffect(() => {
    void load()
  }, [load])

  const loadEarlierRuns = async () => {
    if (!beforeRunId || busy || hasPendingOperation()) return
    await runPageAction(onToast, '无法读取更早批次', () => api.analysisRunSummaries(token, beforeRunId), page => {
      setBeforeRunId(page.length === 50 ? page[page.length - 1].id : undefined)
      if (!page.length) return onToast('已到最早的分析批次')
      setRuns(current => {
        const loaded = new Set(current.map(run => run.id))
        return [...current, ...page.filter(run => !loaded.has(run.id))].sort((a, b) => b.id - a.id)
      })
    }, { isCurrent: ticket(), setBusy })
  }

  const choose = async (run: Pick<AnalysisRun, 'id'>) => {
    if (busy || hasPendingOperation()) return
    invalidate()
    const valid = ticket()
    return runPageAction(onToast, '无法读取分析批次', () => api.analysisRun(token, run.id), detail => {
      setManager(null)
      setOutput(null)
      onViewChange('raw')
      setPaused(false)
      setPreview(null)
      update(detail)
    }, { isCurrent: valid, setBusy: pending => {
      setBusy(pending)
      setSwitchingRun(pending)
    } })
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
        const line = selected.curves.lines.find(item => item.line_id === snapshot.line_id)
        const name = line ? standardCurveLineLabel(line) + ' nm' : snapshot.line_id
        setPreview({ title: `${name} · ${mode === 'image' ? '图像' : '文本'}预览`, html })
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

  const requestedView = selected ? (viewByRun[selected.id] ?? (selected.status === 'completed' && initialView === 'raw' ? 'curve' : initialView)) : initialView
  // Historical links to the retired results and quality views return to the curve.
  const currentView = selected?.status !== 'completed' || !selected.curves.lines.length ? 'raw'
    : requestedView === 'quality' || requestedView === 'samples' ? 'curve' : requestedView
  const showRawOptions = Boolean(selected && manager === 'review' && currentView === 'raw')
  const requestOptions = useCallback(() => { void loadOptions().catch(() => {}) }, [loadOptions])
  const refreshOptions = useCallback(() => { void loadOptions('refresh').catch(() => {}) }, [loadOptions])
  useEffect(() => {
    if (loadedVisit === visit && (manager === 'setup' || showRawOptions)) refreshOptions()
  }, [loadedVisit, manager, refreshOptions, showRawOptions, visit])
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
    visit.save({ selectedRunId: selected?.id ?? null, manager, picker: setup.draft, railCollapsed, viewByRun, lineByRun: lines })
  }, [visit, loadedVisit, selected, manager, setup.draft, railCollapsed, viewByRun, lineByRun, curveLineId])
  const activeSnapshot = curveLine?.snapshots.find((item) => item.id === curveLine.active_curve_snapshot_id)
  const shownSnapshot = curveLine?.snapshots[curveLine.snapshots.length - 1] ?? activeSnapshot
  const standardCurveView = manager === 'review' && currentView !== 'raw' && Boolean(curveLine)
  const qcGroups =
    selected?.quality.latest_snapshot?.groups.filter((group) => !curveLineId || group.line_id === curveLineId) ?? []
  const pendingReviewCount = qcGroups.filter(qcGroupBlocksPublishing).length

  // Keep the dialog on the same group after exclusion so the operator can restore it.
  // Dismissal never accepts a warning or makes the line publishable.
  const lineKey = standardCurveView && selected ? JSON.stringify([selected.id, curveLineId]) : null
  const blockedLine = pendingReviewCount ? lineKey : null
  useLayoutEffect(() => {
    if (blockedLine) setCheckingLine(blockedLine)
    else if (!lineKey) setCheckingLine(null)
  }, [blockedLine, lineKey])

  const lineIndex = selected?.curves.lines.findIndex((line) => line.line_id === curveLine?.line_id) ?? -1
  const fit = curveLine && currentCurveFit(curveLine, selected?.quality.latest_snapshot?.id)
  const lineSaved = Boolean(fit && fit.id === curveLine?.active_curve_snapshot_id)
  const qcId = selected?.quality.latest_snapshot?.id
  const initialFitKey = lineKey && qcId != null ? JSON.stringify([lineKey, qcId]) : null
  useEffect(() => {
    if (!initialFitKey || !selected || !curveLine || busy || !canCurve || currentView !== 'curve'
        || checkingLine === lineKey || !qcGroups.length || pendingReviewCount || fit
        || curveLine.workspace.adjustment_set_id != null || curveQcIsCurrent(shownSnapshot, qcId)
        || attemptedInitialFits.current.has(initialFitKey)) return
    attemptedInitialFits.current.add(initialFitKey)
    setPendingInitialFit(initialFitKey)
    void mutate(() => api.fitAnalysisCurve(token, selected.id, curveLine.line_id, {
      initial_only: true, reason: '进入谱线复核时生成初始标准曲线',
    }), '', undefined, error => {
      const message = error instanceof Error ? error.message : '请检查标准点后重新拟合'
      setInitialFitErrors(current => ({ ...current, [initialFitKey]: message }))
    }).finally(() => setPendingInitialFit(current => current === initialFitKey ? null : current))
  }, [initialFitKey, selected, curveLine, busy, canCurve, currentView, checkingLine, lineKey,
    qcGroups.length, pendingReviewCount, fit, shownSnapshot, qcId, mutate, token])

  const changeView = (view: AnalysisView) => {
    if (!selected) return
    setViewByRun((current) => ({ ...current, [selected.id]: view }))
    onViewChange(view)
  }
  const openReview = () => {
    changeView(selected?.status === 'completed' ? 'curve' : 'raw')
    setManager('review')
  }
  const nextLineDisabled = busy || !selected || !fit?.publishable || pendingReviewCount > 0 ||
    (!canCurve && (!lineSaved || (!nextReviewLine(selected, lineIndex) && !hasCurrentMergedResults(selected))))
  const canReport = canReadReports && canWriteReports
  const currentMerge = selected && hasCurrentMergedResults(selected) ? selected.curves.merges[selected.curves.merges.length - 1] : null
  const closeReview = () => {
    setManager(null)
    onViewChange('raw')
  }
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
      return
    }
    if (!hasCurrentMergedResults(confirmed)) {
      const merged = await mutate(async () => {
        confirmed = await api.mergeAnalysisResults(token, selected.id, '逐线复核完成，合并保存样品结果')
        return confirmed
      }, '')
      if (!merged) return
    }
    if (!hasCurrentMergedResults(confirmed)) return onToast('曲线已变化，请重新复核后再合并')
    closeReview()
    if (!confirmed.curves.merges[confirmed.curves.merges.length - 1]?.results.length) return onToast('曲线已保存，本批没有待报告的试样')
    if (!canReport) return onToast('结果已合并，当前账户没有生成报告的权限')
    setOutput('report')
  }

  const [managedFocus, setManagedFocus] = useState<{ run: number; sample?: number }>()
  const manageSamples: ManageSamples = async (change, focusId) => {
    if (!selected || !canExecute || !canManageSamples || busy || hasPendingOperation() || active.has(selected.status)
      || selected.id !== change.analysis_run_id) throw new Error('当前分析批次无法修改样品列表')
    const valid = ticket()
    setBusy(true)
    try {
      const result = await api.manageSamples(token, change)
      if (!valid()) return
      setManager(null)
      setOutput(null)
      setPreview(null)
      setPaused(false)
      onViewChange('raw')
      if (change.remove_id) setup.change({ sampleIds: setup.draft.sampleIds.filter(id => id !== change.remove_id) })
      refreshOptions()
      if (result.run_id == null) {
        setSelected(null)
        onCurrentRunChange?.(null)
        onToast('已删除最后一条样品，原始文件和历史分析已保留')
        return
      }
      const detail = await api.analysisRun(token, result.run_id).catch(() => {
        throw new Error(`样品列表已保存，请重新打开分析草稿 #${result.run_id}`)
      })
      if (!valid()) return
      setManagedFocus({ run: detail.id, sample: focusId })
      update(detail)
      onToast(change.remove_id ? '已删除所选样品，剩余样品已另建分析草稿' : '样品顺序已保存，已另建分析草稿')
    } finally { if (valid()) setBusy(false) }
  }

  const saveSampleNames = async (ids: number[], numbering: AnalysisSampleNumber[] | null) => {
    if (!selected || !canExecute || busy || active.has(selected.status)) return false
    return mutate(() => api.createAnalysisRun(token, {
      name: selected.name, acquisition_sample_ids: ids,
      method_version_id: selected.method_version_id, calculation_profile: selected.calculation_profile,
      slow_mode: false,
      ...(numbering ? { sample_numbering: numbering } : { sample_names: ids.map(() => '') })
    }), numbering ? '当前分析副本的样品编号已保存' : '当前分析副本的样品编号已清除')
  }

  const reviewTitle = standardCurveView ? '标准曲线' : '分析结果与复核'
  const runsFailure = runsError && (
    <div role="alert" className="auth-error">
      <span>无法读取分析批次。{runsError}</span>
      <button type="button" className="secondary-button" disabled={busy} onClick={() => void load()}>重新读取分析批次</button>
    </div>
  )
  const managerContent = manager === 'review' && selected && (
    <div className={`analysis-manager${standardCurveView ? ' standard-curve-manager' : ''}`}>
      <section className="surface analysis-detail">
        {standardCurveView && activeSnapshot && !curveQcIsCurrent(activeSnapshot, qcId) && (
          <p className="analysis-curve-message" role="status">
            {fit ? '本线质控已变化，请按「下一谱线」确认新曲线。' : '本线质控已变化，请复核新的拟合结果。'}
          </p>
        )}
        {!standardCurveView && <div className="analysis-status-row">
          <div>
            <h2>{selected.name}</h2>
            <span className={`analysis-status ${selected.status}`}>{statusLabels[selected.status]}</span>
            <p>
              {selected.method_name} v{selected.method_version} · <span title={selected.calculation_profile}>{calculationProfileLabel(selected.calculation_profile)}</span>
            </p>
          </div>
        </div>}
        {(selected.failure_code || selected.failure_message) && (
          <div className="analysis-failure">
            <ShieldAlert size={17} />
            <div>
              <strong>{selected.failure_code}</strong>
              <span>{selected.failure_message}</span>
            </div>
          </div>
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
              disabled={actionBusy} onBusyChange={setIntensityBusy}
              canPrint={canPrint} canSaveMethod={canSaveMethod} canExecute={canExecute} onToast={onToast}/>}
          </div>
        )}
        {standardCurveView && !selected.quality.latest_snapshot && (
          <div className="analysis-progress-actions" role="alert">
            <span>尚无重复性统计，完成检查后才能拟合。</span>
            {canQuality && <button type="button" disabled={busy} onClick={() => void mutate(
              () => api.recalculateAnalysisQuality(token, selected.id), '已完成重复性统计'
            )}>重新统计</button>}
          </div>
        )}
        {standardCurveView && initialFitKey && !fit && (
          pendingInitialFit === initialFitKey
            ? <p className="analysis-curve-message" role="status">正在生成初始标准曲线…</p>
            : initialFitErrors[initialFitKey] && <p className="analysis-curve-message auth-error" role="alert">
                无法生成初始曲线。{initialFitErrors[initialFitKey]}
              </p>
        )}
        {currentView !== 'raw' && (
          <div className="analysis-review-content">
            {curveLine && (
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
                corrections={{
                  open: currentView === 'standards',
                  toggle: open => changeView(open ? 'standards' : 'curve'),
                  render: controls => <AnalysisStandards controls={controls}
                    curveLine={curveLine} selected={selected} setAdjustments={setAdjustments}
                    adjustments={adjustments} busy={busy || Boolean(pendingReviewCount)}
                    canCurve={canCurve} curveAction={curveAction} />
                }}
                repeatability={pendingReviewCount || qcGroups.some(qcGroupReviewed)
                  ? { pending: pendingReviewCount, check: () => setCheckingLine(lineKey) } : undefined}
                next={{ disabled: nextLineDisabled, action: () => void nextLine() }}
              />
            )}
          </div>
        )}
        {selected.status === 'completed' && !standardCurveView && curveLine && <div className="analysis-progress-actions">
          <button type="button" className="secondary-button" disabled={busy} onClick={() => changeView('curve')}>查看标准曲线</button>
          <button className="secondary-button" disabled={busy || lineIndex <= 0}
            onClick={() => { setLineByRun((current) => ({ ...current, [selected.id]: selected.curves.lines[lineIndex - 1].line_id })); changeView('curve') }}>上一条谱线</button>
          <button className="primary-button" disabled={nextLineDisabled}
            onClick={() => void nextLine()}>下一谱线</button>
        </div>}

      </section>
    </div>
  )

  return (
    <div className={`page-content analysis-page refined-page remaining-page analysis-workbench analysis-legacy-page${manager === 'review' ? ' analysis-review-open' : ''}`} data-navigation-view={currentView}>
      <section className="analysis-hero">
        <div className="analysis-title"><span className="analysis-title-icon"><BarChart3 className="page-title-glyph" size={22} strokeWidth={1.75} aria-hidden="true" /></span><div><h1>样品分析</h1></div></div>
        <div className="analysis-header-actions file-actions">
          <AnalysisSpectralNotices key={selected?.id} notices={notices} busy={busy} />
          <button className="secondary-button" type="button" onClick={setup.openPicker}
            disabled={!canExecute || busy || active.has(selected?.status ?? '')}>
            <ListChecks size={16} aria-hidden="true" />选择谱图
          </button>
          <OpenLegacyFile onBusyChange={setBusy} token={token} purpose="analysis" label="打开样品文件" disabled={!canExecute || busy || active.has(selected?.status ?? '')} onOpened={setup.openLegacy} onSamples={canExecute ? setup.openSamples : undefined} />
          {!manager && canReview(selected) && <button type="button" className="secondary-button" disabled={busy} onClick={openReview}>
            {selected?.status === 'completed' ? '显示结果' : '查看测量记录'}
          </button>}
          <select aria-label="选择分析批次" value={selected?.id ?? ''} disabled={busy || active.has(selected?.status ?? '')} onChange={event => {
            if (event.target.value === 'earlier') return void loadEarlierRuns()
            const run = runs.find(item => item.id === Number(event.target.value))
            if (run) void choose(run)
          }}>
            <option value="">选择分析批次</option>{runs.map(run => <option key={run.id} value={run.id}>#{run.id} · {run.name} · {
              selected?.id === run.id && active.has(run.status) ? (busy && !paused ? '分析中' : '测量已暂停') : statusLabels[run.status]
            }</option>)}
            {beforeRunId && <option value="earlier">加载更早批次…</option>}
          </select></div>
      </section>
      {!manager && runsFailure}
      <AnalysisDesk key={selected?.id ?? 'empty'} token={token} run={selected} canReadMethods={canReadMethods}
        canReadConcentrations={canReadConcentrations}
        canSaveMethod={canSaveMethod} canPrint={canPrint} canExecute={canExecute}
        information={information}
        revision={spectrumRevision}
        onManageSamples={canExecute && canManageSamples ? manageSamples : undefined}
        initialSampleId={managedFocus && managedFocus.run === selected?.id ? managedFocus.sample : undefined}
        sampleSources={options?.samples}
        sampleNamesOptionsStatus={!options && optionsStatus} onRequestSampleNames={requestOptions}
        repeatDefaults={options?.method_versions.find(method => method.method_version_id === selected?.method_version_id)?.repeat_defaults}
        onSaveSampleNames={saveSampleNames} onShowRail={() => setRailCollapsed(false)}
        onReview={canReview(selected) ? openReview : undefined} reviewOpen={manager === 'review'}
        busy={busy} switchingRun={switchingRun} paused={paused} railCollapsed={railCollapsed} followSample={options?.preferences?.look_band} onHideRail={() => setRailCollapsed(true)}
        onViewMerges={selected?.curves.merges.length ? () => setOutput('history') : undefined}
        onReport={canReport && currentMerge?.results.length ? () => setOutput('report') : undefined}
        onToast={onToast} onPrepare={setup.openPicker}
        onStart={calibration => void act(selected?.status === 'draft' ? 'start' : 'step', calibration)}
        canIntervene={canIntervene} adjustedPosition={adjustedPosition} onAdjust={setAdjustedPosition}
        onPause={pause} onObservationReady={observationReady} readObservation={readObservation}
        onClose={async () => {
          const valid = ticket()
          if (selected && active.has(selected.status) && !await act('cancel')) return
          if (!valid()) return
          invalidate()
          setSelected(null)
          setSwitchingRun(false)
          setManager(null)
          onCurrentRunChange?.(null)
          setPreview(null)
          setPaused(false)
          setBusy(false)
        }} />
      {manager === 'setup' && (
        <ViewerDialog title={setup.pickerTitle} onClose={() => setManager(null)} closeDisabled={busy}>
          {runsFailure || (loadedVisit !== visit ? <p role="status">正在读取分析批次…</p> :
            <AnalysisSetup setup={setup} options={options} optionsStatus={optionsStatus} busy={busy} canExecute={canExecute} />)}
        </ViewerDialog>
      )}
      {manager === 'review' && selected && (
        <section className="analysis-inline-review" aria-labelledby="analysis-review-title">
          <header className="analysis-inline-review-header">
            <h2 id="analysis-review-title">{reviewTitle}</h2>
            <button type="button" className="secondary-button" disabled={busy} onClick={closeReview}>关闭</button>
          </header>
          {managerContent}
        </section>
      )}
      {selected && lineKey && checkingLine === lineKey && (
        <AnalysisQuality key={lineKey} selected={selected} busy={busy} canQuality={canQuality}
          token={token} mutate={mutate} qcGroups={qcGroups} onClose={() => setCheckingLine(null)} />
      )}
      {output === 'history' && selected && (
        <AnalysisSamples selected={selected} onClose={() => setOutput(null)} />
      )}
      {output === 'report' && selected && canReport && Boolean(currentMerge?.results.length) && (
        <AnalysisReportDialog key={`report-${selected.id}-${currentMerge?.id}`} token={token} run={selected}
          canWrite={canWriteReports} canExport={canExportReports} onClose={() => setOutput(null)} onToast={onToast} />
      )}
      {selected?.id === calculationRunId && selected.status === 'completed' && !actionBusy && (
        <AnalysisCalculationDialog
          key={`calculation-${selected.id}`} token={token} runId={selected.id} runName={selected.name} defaults={options?.intensity_output_defaults}
          notices={notices}
          canPrint={canPrint} canSaveMethod={canSaveMethod} canExecute={canExecute}
          onClose={() => setCalculationRunId(null)}
          onDefaultsSaved={saveOutputDefaults}
          onConfirm={message => {
            setCalculationRunId(null)
            openReview()
            if (message) onToast(message)
          }}
        />
      )}
      {preview && (
        <ViewerDialog title={preview.title} onClose={() => setPreview(null)}>
          <PreviewFrame fit="curve" className="standard-curve-preview" title={preview.title} srcDoc={preview.html} />
        </ViewerDialog>
      )}
    </div>
  )
}
