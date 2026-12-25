import { useCallback, useContext, useLayoutEffect, useMemo, useReducer, useRef, useState } from 'react'
import { Database, RefreshCw } from 'lucide-react'
import { api, type PostProcessingRun } from '../../api'
import { SectionHeading } from '../../components/SectionHeading'
import { PageFileActions } from '../../components/PageFileActions'
import { OpenLegacyFile, type LegacyOpened, type OpenedOutput } from '../../components/OpenLegacyFile'
import { ConfirmationContext } from '../../components/ActionConfirmation'
import { FormFeedback, useFormFeedback } from '../../components/FormFeedback'
import { useWorkbenchVisit, type WorkbenchIdentity } from '../../stores/workbenchStore'
import { recalculationIsDirty, type RegisterDirtyGuard } from '../../layout/navigationGuard'
import { StandardCurveWorkspace, standardCurveLineLabel } from '../analysis/StandardCurveWorkspace'
import { pdtConfirmation } from './pdtConfirmation'
import { RecalculationSettings } from './RecalculationSettings'
import { availableSnapshots, changeSelection, curvesByLine, initialSelection, pdtStatus, selectPdt, unloadedChoices, type SelectionChange } from './recalculationSelection'
import { useRecalculationCatalog, type Restored } from './useRecalculationCatalog'
import { useRecalculationCurves } from './useRecalculationCurves'
import { MatrixExport, RecentRecalculations, type MatrixTarget } from './RecalculationOutput'

type Props = WorkbenchIdentity & {
  actionsTarget?: HTMLElement | null
  active?: boolean
  embedded?: boolean
  token: string
  registerDirtyGuard: RegisterDirtyGuard
  view: 'recalculate' | 'reports' | 'intensity'
  canWrite: boolean
  canExecute: boolean
  canExport: boolean
  onToast: (message: string) => void
}

export function PostProcessingPage({
  actionsTarget,
  active = true,
  embedded = false,
  token,
  userId,
  permissionsKey,
  methodVersionId: scopedMethodVersionId,
  registerDirtyGuard,
  view,
  canExecute,
  canExport,
  onToast
}: Props) {
  const visit = useWorkbenchVisit('postprocessing', { userId, permissionsKey, methodVersionId: scopedMethodVersionId }, token)
  const [selection, change] = useReducer(changeSelection, initialSelection)
  const { methodVersionId, profile, selectedSources, selectedCurves, intensityFile } = selection
  const [sourceQuery, setSourceQuery] = useState('')
  const [viewedId, setViewedId] = useState<number>()
  const [confirmedSelection, setConfirmedSelection] = useState<string>()
  const [target, setTarget] = useState<MatrixTarget>({ exportBatch: '', format: 'csv', filename: 's18-export' })
  const changeTarget = (fields: Partial<MatrixTarget>) => setTarget(current => ({ ...current, ...fields }))
  const [lastBatch, setLastBatch] = useState<PostProcessingRun>()
  const [workingVisit, setWorkingVisit] = useState<typeof visit | null>(null)
  const working = workingVisit === visit
  // A renewed token keeps the workspace and drafts, but an old request may not
  // release the new visit's busy state.
  const setBusy = (busy: boolean) => setWorkingVisit(current => busy ? visit : current === visit ? null : current)
  const [setupOpen, setSetupOpen] = useState(false)
  const setupButton = useRef<HTMLButtonElement>(null)
  const wasSetupOpen = useRef(false)
  const recalculateFeedback = useFormFeedback()
  const confirm = useContext(ConfirmationContext)

  const initialize = useCallback((saved: Restored | null, defaultMethod?: number) => {
    if (!saved) {
      change({ type: 'method', id: defaultMethod })
      return
    }
    const { methodVersionId, profile, selectedSources, selectedCurves, sourceQuery, viewedCurveId,
      format, filename, setupOpen } = saved
    change({ type: 'restore', selection: { methodVersionId, profile, selectedSources, selectedCurves, intensityFile: saved.intensityFile } })
    setSourceQuery(sourceQuery)
    setViewedId(viewedCurveId)
    setTarget(current => ({ ...current, format, filename }))
    setSetupOpen(setupOpen)
  }, [])
  const { ready, options, runs, refresh, pagination } = useRecalculationCatalog({ visit, active, token, onToast, onInitialize: initialize })

  useLayoutEffect(() => {
    if (!setupOpen && wasSetupOpen.current) setupButton.current?.focus()
    wasSetupOpen.current = setupOpen
  }, [setupOpen])

  const confirmationRecords = pdtConfirmation(options, selectedSources, methodVersionId)
  const selectionKey = JSON.stringify([methodVersionId, profile, selectedSources, confirmationRecords])
  const allowOlderMethod = confirmationRecords.length > 0 && confirmedSelection === selectionKey
  useLayoutEffect(() => { setConfirmedSelection(undefined) }, [selectionKey, visit])
  const availableCurves = useMemo(() => availableSnapshots(options, selection), [options, selection])
  const pdt = pdtStatus(options, selection)
  const unloaded = unloadedChoices(options, selection)
  const missingChoices = unloaded.sources.length > 0 || unloaded.curves.length > 0
  const focusResult = Number(selectedSources.find(id => id.startsWith('result:'))?.split(':')[1]) || undefined
  const selectedMethod = options.methods.find(method => method.method_version_id === methodVersionId)
  const configure = (action: SelectionChange) => {
    if (action.type === 'sources' || action.type === 'profile' || action.type === 'method') {
      const next = changeSelection(selection, action)
      setViewedId(undefined)
      change({ type: 'restore', selection: selectPdt(options, next, action.type === 'sources') })
    } else change(action)
  }
  const emptyMessage = pdt.issue || (pdt.pdtOnly
    ? '未找到可用曲线，请核对方法中已保存的标准点强度或在样品分析中拟合曲线'
    : '请选择有可用曲线的目标方法和计算模式')
  const byLine = curvesByLine(availableCurves)
  const viewedCurve = availableCurves.find((curve) => curve.id === viewedId)
    ?? availableCurves.find((curve) => selectedCurves.includes(curve.id)) ?? availableCurves[0]
  const curveId = viewedCurve?.id
  const toggleCurve = (curve: typeof availableCurves[number]) => {
    setViewedId(curve.id)
    change({ type: 'curve', curve, available: availableCurves })
  }
  const { details, draft, drafts, draftPending, workspace, curveError, fitting, fitDraft, adjustDraft, restoreDraft, clearDrafts } =
    useRecalculationCurves({ active, token, selection, curveId, editable: canExecute && !working, onToast })
  const busy = working || fitting

  const dirty = recalculationIsDirty(drafts, lastBatch?.status === 'completed')
  useLayoutEffect(() => {
    if (active && dirty) return registerDirtyGuard(() => ({ reason: '重算曲线有未提交的草稿，确定放弃并继续？' }))
  }, [active, dirty, registerDirtyGuard])
  useLayoutEffect(() => {
    if (active && ready) visit.save({
      methodVersionId, profile, selectedSources, sourceQuery, selectedCurves, intensityFile, viewedCurveId: curveId,
      allowOlderMethod, format: target.format, filename: target.filename, setupOpen
    })
  }, [active, ready, visit, methodVersionId, profile, selectedSources, sourceQuery, selectedCurves, intensityFile, curveId,
    allowOlderMethod, target, setupOpen])

  const pendingBatch = useRef<symbol | null>(null)
  useLayoutEffect(() => {
    setLastBatch(undefined)
    return () => { pendingBatch.current = null }
  }, [selection, allowOlderMethod, drafts])
  useLayoutEffect(() => () => { pendingBatch.current = null }, [active, visit])

  const recalculate = async () => {
    if (busy || !canExecute || missingChoices || pdt.issue) return
    const missing = [!selectedSources.length && 'source_record_ids', !methodVersionId && 'method_version_id',
      !selectedCurves.length && 'curve_snapshot_ids'].filter((value): value is string => typeof value === 'string')
    if (missing.length) {
      recalculateFeedback.show('请选齐源记录、方法版本和曲线', missing)
      return
    }
    if (!methodVersionId) return
    if (draftPending) return onToast('请先重新拟合所选曲线的草稿')
    recalculateFeedback.clear()
    const request = Symbol()
    pendingBatch.current = request
    setBusy(true)
    try {
      const curveDrafts = selectedCurves.flatMap((id) => {
        const fitted = drafts[id]?.fittedRequest
        return fitted ? [[id, fitted] as const] : []
      })
      const batch = await api.recalculatePostprocessing(token, {
        ...(allowOlderMethod ? { allow_older_method: true } : {}),
        source_record_ids: selectedSources,
        ...(intensityFile && { intensity_run_id: intensityFile.runId }),
        method_version_id: methodVersionId,
        calculation_profile: profile,
        curve_snapshot_ids: selectedCurves,
        ...(curveDrafts.length ? { curve_drafts: Object.fromEntries(curveDrafts) } : {})
      })
      if (request !== pendingBatch.current) return
      setLastBatch(batch)
      if (batch.status === 'completed') {
        changeTarget({ exportBatch: `recalc:${batch.id}` })
      }
      onToast(batch.status === 'completed' ? '重算已完成' : '重算已阻断，请查看批次诊断')
      await refresh(undefined, true)
    } catch (error) {
      if (request !== pendingBatch.current) return
      recalculateFeedback.report(error, '重算失败', {
        postprocessing_selection_empty: 'source_record_ids', postprocessing_method_not_found: 'method_version_id',
        postprocessing_curve_draft_unselected: 'curve_snapshot_ids', postprocessing_source_kind_invalid: 'source_record_ids',
      })
    } finally {
      setBusy(false)
    }
  }

  const [recalculateActionsTarget, setRecalculateActionsTarget] = useState<HTMLDivElement | null>(null)
  const openIntensity = async (result: LegacyOpened | OpenedOutput): Promise<void | false> => {
    if (dirty && !await confirm?.({ title: '切换强度文件', message: '当前重算曲线有未提交的草稿，切换文件将放弃这些调整。', confirmLabel: '放弃并切换' })) return false
    const work = 'source_record_ids' in result
    const catalog = await refresh(work ? undefined : result.record_ids[0], false, work ? result.run_id : undefined)
    if (!catalog) return false
    const next = work ? {
      intensityFile: { runId: result.run_id, sources: result.source_record_ids },
      methodVersionId: result.method_version_id, profile: result.calculation_profile,
      selectedSources: result.source_record_ids, selectedCurves: result.curve_snapshot_ids,
    } : changeSelection(initialSelection, { type: 'opened', ids: result.record_ids.map(id => `result:${id}`) })
    if (work && (!next.selectedSources.length || unloadedChoices(catalog, next).sources.length)) {
      throw new Error('未找到强度文件对应的全部样品，无法切换重算批次')
    }
    const opened = selectPdt(catalog, next, true)
    if (work && opened.selectedCurves.length !== next.selectedCurves.length) {
      throw new Error('强度文件对应的曲线版本不可用，请核对批次')
    }
    clearDrafts()
    setLastBatch(undefined)
    change({ type: 'restore', selection: opened })
    if (pdtStatus(catalog, opened).issue || !opened.selectedCurves.length) setSetupOpen(true)
    setViewedId(undefined)
    setConfirmedSelection(undefined)
    recalculateFeedback.clear()
    setSourceQuery('')
  }
  const refreshActions = <PageFileActions target={view === 'recalculate' ? recalculateActionsTarget : actionsTarget} hidden={!active}>
    <OpenLegacyFile onBusyChange={setBusy} token={token} purpose="recalculate" label="打开强度文件"
      disabled={busy || !ready} onOpened={async result => { await openIntensity(result) }} onOutput={openIntensity} />

    <span className="postprocessing-count-pill"><Database size={14}/>{options.sources.length} 条源记录</span>
    <button className="secondary-button" disabled={busy} onClick={() => void refresh(focusResult, false, intensityFile?.runId)}><RefreshCw size={15}/>刷新数据</button>
  </PageFileActions>
  const executeButton = <button type="button" className="primary-button postprocessing-recalculate-button"
    disabled={!canExecute || !selectedSources.length || !selectedCurves.length || busy || draftPending
      || missingChoices || !!pdt.issue || (confirmationRecords.length > 0 && !allowOlderMethod)}
    onClick={() => void recalculate()}>执行精确重算</button>
  const samplePreview = (lastBatch?.result?.sources ?? []).flatMap((source) => (source.lines ?? [])
    .filter((line) => line.curve_snapshot_id === curveId)
    .map((line) => ({ ...line, intensity: line.quantitative_signal,
      sample_name: line.repeat_index == null ? line.sample_name : `${line.sample_name} [${line.repeat_index}]` })))
  const orderedLines = [...byLine.values()]
  if (pdt.pdtOnly) orderedLines.reverse()
  const nextCurve = viewedCurve && orderedLines[orderedLines.findIndex(line => line.line_id === viewedCurve.line_id) + 1]
  return (
    <div
      className="page-content postprocessing-page refined-page remaining-page"
      data-testid="postprocessing-page"
      data-navigation-view={view}
    >
      {!embedded && view !== 'recalculate' && <section className="page-action-toolbar">
        {refreshActions}
      </section>}

      {(embedded || view === 'recalculate') && refreshActions}
      <div className="postprocessing-workbench">
        <section style={view === 'recalculate' || view === 'intensity' ? undefined : { display: 'none' }} className="surface postprocessing-surface postprocessing-recalculation-surface">
          <div className="surface-heading">
            <SectionHeading title={<>{view === 'recalculate' ? '确切版本重算' : '结果来源'}</>} />
            {view === 'recalculate' && <button ref={setupButton} type="button" className="secondary-button" disabled={busy || !ready}
              onClick={() => setSetupOpen(true)}>重算设置 · {selectedSources.length} 源 / {selectedCurves.length} 曲线</button>}
            <div ref={setRecalculateActionsTarget} className="page-file-actions-slot" />
          </div>
          {intensityFile && <div className="recalculation-pdt-info" role="status">
            使用文件强度 · 分析批次 #{intensityFile.runId}
          </div>}
          {!setupOpen && <FormFeedback feedback={recalculateFeedback} />}
          {view === 'recalculate' && ready && missingChoices && !setupOpen &&
            <div role="status">部分已选记录或曲线未加载，请在重算设置中加载更早的数据或取消对应选择。</div>}
          {view === 'recalculate' && pdt.pdtOnly && selectedMethod && !pdt.issue && <div className="recalculation-pdt-info">
            <strong>{selectedMethod.name} · v{selectedMethod.version}</strong>
            <span>旧版兼容</span>
            {confirmationRecords.length > 0 && <label className="checkbox-row">
              <input type="checkbox" disabled={busy} checked={allowOlderMethod}
                onChange={event => setConfirmedSelection(event.target.checked ? selectionKey : undefined)} />
              {confirmationRecords.join('、')}，已核对方法修改，允许重算
            </label>}
          </div>}

          {view === 'recalculate' && <div className="recalculation-curve-surface">
            {details && workspace && viewedCurve ? <StandardCurveWorkspace key={viewedCurve.id} line={details} workspace={workspace}
              profile={profile} shownSnapshot={draft?.snapshot ?? details.snapshot} previousSnapshot={draft?.previousSnapshot}
              currentFit={!draft || Boolean(draft.fittedRequest)}
              canEdit={canExecute && !busy} adjust={adjustDraft} fit={() => void fitDraft(viewedCurve.id, workspace)}
              samplePreview={samplePreview}
              status={lastBatch?.status === 'completed' ? '重算已完成，请查看数据预览'
                : lastBatch?.status === 'blocked' ? lastBatch.result?.blocked?.[0]?.message || '重算已阻断，请查看批次诊断'
                : draft ? '本次重算草稿已拟合' : viewedCurve.curve_source === 'method_standards' ? '按方法标准点拟合' : `曲线快照 #${viewedCurve.id}`}
              toolbar={<>
                <button type="button" disabled={busy || !nextCurve} onClick={() => nextCurve && setViewedId(nextCurve.id)}>下一谱线</button>
                <select aria-label="重算谱线和曲线版本" disabled={busy} value={viewedCurve.id} onChange={(event) => setViewedId(Number(event.target.value))}>
                  {availableCurves.map((curve) => <option key={curve.id} value={curve.id}>
                    {curve.element && curve.wavelength_nm != null ? standardCurveLineLabel({element: curve.element, wavelength_nm: curve.wavelength_nm}) : curve.line_id} · {curve.curve_source === 'method_standards' ? '方法标准点' : `#${curve.id}`}
                  </option>)}
                </select>
                <label><input type="checkbox" checked={selectedCurves.includes(viewedCurve.id)} disabled={busy}
                  onChange={() => toggleCurve(viewedCurve)} />用于重算</label>
                {draft && <button type="button" disabled={busy} onClick={restoreDraft}>恢复曲线快照</button>}
                {executeButton}
              </>}
            /> : <div className="postprocessing-empty">{curveError || (viewedCurve ? '正在读取标准曲线…' : emptyMessage)}</div>}
          </div>}

          {view === 'recalculate' && setupOpen && <RecalculationSettings
            options={options} selection={selection} change={configure} emptyMessage={emptyMessage} pagination={pagination} unloaded={unloaded}
            availableCurves={availableCurves} toggleCurve={toggleCurve}
            sourceQuery={sourceQuery} setSourceQuery={setSourceQuery}
            confirmation={{ records: confirmationRecords, checked: allowOlderMethod,
              set: checked => setConfirmedSelection(checked ? selectionKey : undefined) }}
            feedback={recalculateFeedback} onClose={() => setSetupOpen(false)}
          />}
          <RecentRecalculations runs={runs} />
        </section>
      </div>

      <MatrixExport token={token} visible={view === 'intensity'} canExport={canExport} runs={runs}
        target={target} onChange={changeTarget} selectedSources={selectedSources}
        busy={busy} setBusy={setBusy} refresh={refresh} onToast={onToast} />
    </div>
  )
}
