import { runPageAction } from '../../layout/runPageAction'
import { useFormFeedback } from '../../components/FormFeedback'
import { OutputFileActions, OutputSourceSelect, useOutputSources, type OutputSource } from '../postprocessing/OutputSources'
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ReportBuilder, type ReportDraft, type ReportSource } from './ReportBuilder'
import type { ReportSummary } from '../../api/reports'
import { ReportExportPanel } from './ReportExportPanel'
import { ReportOutput, ReportPreview, ReportSampleNumbers, type ReportPreviewState } from './ReportOutput'
import { api, type PrinterOption, type Report, type ReportTemplate } from '../../api'

type Props = { source: ReportSource | null; onSourceChange: (source: ReportSource) => void; actionsTarget?: HTMLElement | null; actionsActive?: boolean; canReadAnalysis?: boolean; token: string; canWrite: boolean; canExport: boolean; onToast: (message: string) => void }
type SelectedPreview = ReportPreviewState & { reportId: number; requestId: number; selectionId: number }
const reportPageSize = 50

function reportInput(item?: OutputSource): ReportSource | null {
  if (!item || (item.kind !== 'dat' && item.kind !== 'analysis')) return null
  const data = { id: item.record_id, name: item.name, sampleCount: item.record_count }
  return item.kind === 'dat' ? { ...data, kind: 'dat' } : { ...data, kind: 'analysis', status: 'completed' }
}

export function ReportsPage({ source, onSourceChange, actionsTarget, actionsActive = true, canReadAnalysis = true, token, canWrite, canExport, onToast }: Props) {
  const catalog = useOutputSources(token, 'reports', actionsActive)
  const preferred = source ?? reportInput(catalog.source)
  const currentSource = preferred?.kind === 'analysis' && (!canReadAnalysis || preferred.status !== 'completed') ? null : preferred
  const choose = (item: OutputSource) => {
    const next = reportInput(item)
    if (next) onSourceChange(next)
  }
  const [reports, setReports] = useState<ReportSummary[]>([])
  const [olderBefore, setOlderBefore] = useState<number>()
  const [listLoading, setListLoading] = useState(false)
  const [templates, setTemplates] = useState<ReportTemplate[]>([])
  const [printers, setPrinters] = useState<PrinterOption[]>([])
  const [active, setActive] = useState<Report | null>(null)
  const [selected, setSelected] = useState<ReportSummary | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState<string | null>(null)
  const createFeedback = useFormFeedback()
  const [building, setBuilding] = useState(false)
  const busy = building || catalog.busy
  const [outputBusy, setOutputBusy] = useState(false)
  const [previewState, setPreviewState] = useState<SelectedPreview | null>(null)
  const [previewLoading, setPreviewLoading] = useState<Report | null>(null)

  const actionsActiveRef = useRef(actionsActive)
  const detailRequest = useRef(0)
  const previewRequest = useRef(0)
  const listRequest = useRef(0)
  const resourcesRequest = useRef(0)
  const creating = useRef(false)
  const outputLock = useRef(false)
  useLayoutEffect(() => () => { listRequest.current++; resourcesRequest.current++ }, [token])
  useLayoutEffect(() => () => { detailRequest.current++; previewRequest.current++ }, [token])
  const closePreview = () => {
    previewRequest.current++
    setPreviewState(null)
    setPreviewLoading(null)
  }
  useLayoutEffect(() => {
    detailRequest.current++
    closePreview()
    setActive(null)
    setSelected(null)
    setDetailLoading(false)
    setDetailError(null)
    createFeedback.clear()
  }, [currentSource?.kind, currentSource?.id])

  useLayoutEffect(() => {
    actionsActiveRef.current = actionsActive
    if (!actionsActive) closePreview()
  }, [actionsActive])

  const loadReports = useCallback((beforeId?: number) => {
    const request = ++listRequest.current
    return runPageAction(onToast, '无法加载报告列表',
      () => api.reports(token, { beforeId, limit: reportPageSize + 1 }), next => {
        const page = next.slice(0, reportPageSize)
        setOlderBefore(next.length > reportPageSize ? page[page.length - 1].id : undefined)
        setReports(current => beforeId ? [...current, ...page] : page)
      }, { setBusy: setListLoading, isCurrent: () => request === listRequest.current })
  }, [token, onToast])
  const load = useCallback(async () => {
    const request = ++resourcesRequest.current
    await Promise.all([
      loadReports(),
      api.reportTemplates(token).then((next) => {
        if (request === resourcesRequest.current) setTemplates(next)
      }, (error: unknown) => {
        if (request === resourcesRequest.current) onToast(error instanceof Error ? error.message : '无法加载报告模板')
      }),
      api.reportPrinters(token).then((next) => {
        if (request === resourcesRequest.current) setPrinters(next.printers)
      }, () => {
        if (request === resourcesRequest.current) setPrinters([])
      }),
    ])
  }, [loadReports, token, onToast])
  useEffect(() => { void load() }, [load])
  const selectReport = async (report: ReportSummary) => {
    const requestId = ++detailRequest.current
    closePreview()
    setSelected(report)
    setActive(null)
    setDetailLoading(true)
    setDetailError(null)
    try {
      const next = await api.report(token, report.id)
      if (requestId === detailRequest.current) {
        setActive(next)
        setSelected(next)
      }
    } catch (error) {
      if (requestId === detailRequest.current) {
        const message = error instanceof Error ? error.message : '无法读取报告详情'
        setDetailError(message)
        onToast(message)
      }
    } finally {
      if (requestId === detailRequest.current) setDetailLoading(false)
    }
  }
  const refreshReports = () => {
    void load()
    // A draft can have been confirmed elsewhere, even outside the first page.
    if (selected) void selectReport(selected)
  }
  const create = async (input: ReportDraft) => {
    if (!currentSource) return onToast('请先打开要建立报告的数据')
    if (!canWrite || busy || creating.current || !actionsActiveRef.current) return
    createFeedback.clear()
    creating.current = true
    setBuilding(true)
    const requestId = ++detailRequest.current
    closePreview()
    setDetailLoading(false)
    setDetailError(null)
    try {
      const next = await api.createReport(token, input)
      setReports((current) => [next, ...current.filter((item) => item.id !== next.id)])
      void loadReports()
      if (requestId === detailRequest.current) {
        setSelected(next)
        setActive(next)
        await preview(next)
      }
    } catch (error) {
      if (requestId === detailRequest.current) createFeedback.report(error, '报告建立失败', {
        report_template_not_found: 'template_key', report_arrangement_invalid: 'arrangement',
        report_matrix_ambiguous: 'table_layout',
        report_dat_selection_invalid: 'legacy_result_ids', report_runs_invalid: 'analysis_run_ids',
        report_rows_empty: Object.entries(input.filters).filter(([, value]) => value.trim()).map(([key]) => `filters.${key}`),
      })
    } finally {
      creating.current = false
      setBuilding(false)
    }
  }
  const preview = async (report: Report) => {
    if (!actionsActiveRef.current) return
    const requestId = ++previewRequest.current
    const selectionId = detailRequest.current
    const isCurrent = () => requestId === previewRequest.current && selectionId === detailRequest.current
    setPreviewState(null)
    setPreviewLoading(report)
    try {
      const markup = await api.reportPreview(token, report.id)
      if (isCurrent()) setPreviewState({ title: `${report.report_number} v${report.version} · 报告预览`,
        html: markup, reportId: report.id, requestId, selectionId })
    } catch (error) {
      if (isCurrent()) onToast(error instanceof Error ? error.message : '预览失败')
    } finally {
      if (isCurrent()) setPreviewLoading(null)
    }
  }
  const runOutput = async (action: () => Promise<void>) => {
    if (outputLock.current) return
    outputLock.current = true
    setOutputBusy(true)
    try {
      await action()
    } finally {
      outputLock.current = false
      setOutputBusy(false)
    }
  }
  // Refreshing the first page must not leave a selected historical report
  // with an empty selector and an unrelated-looking preview button.
  const listed = selected && !reports.some(item => item.id === selected.id) ? [...reports, active ?? selected] : reports
  return <div className="page-content reports-page refined-page remaining-page" data-testid="reports-page">
    <OutputFileActions catalog={catalog} target={actionsTarget} disabled={building || outputBusy}
      canReadAnalysis={canReadAnalysis} onChoose={choose} onRefresh={refreshReports} />
    <div className="reports-grid">
      <ReportBuilder key={currentSource ? `${currentSource.kind}-${currentSource.id}` : 'empty'} source={currentSource}
        sourcePicker={<OutputSourceSelect catalog={catalog} disabled={building || outputBusy}
          field={createFeedback.field('analysis_run_ids', 'legacy_result_ids')} onChoose={choose}
          value={currentSource ? (currentSource.kind === 'dat' ? 'dat:' : '') + currentSource.id : ''} />}
        templates={templates}
        canWrite={canWrite} busy={busy || outputBusy} onCreate={create} onToast={onToast} feedback={createFeedback} />
      <ReportOutput reports={listed} active={active} selectedId={selected?.id}
        listLoading={listLoading} loadOlder={olderBefore ? () => loadReports(olderBefore) : undefined}
        loading={detailLoading} error={detailError} retry={() => selected ? selectReport(selected) : Promise.resolve()}
        disabled={busy}
        selectReport={selectReport} preview={preview} />
    </div>
    <ReportPreview previewLoading={previewLoading} previewState={previewState} closePreview={closePreview}>
      {active && previewState?.reportId === active.id && <ReportSampleNumbers report={active} />}
      {active && previewState?.reportId === active.id && <ReportExportPanel token={token} report={active}
        printers={printers} canWrite={canWrite} canExport={canExport} pending={outputBusy} onToast={onToast} closePreview={closePreview}
        isCurrent={() => actionsActiveRef.current && previewState.requestId === previewRequest.current &&
          previewState.selectionId === detailRequest.current} run={runOutput}
        onConfirmed={(report) => {
          if (previewState.selectionId !== detailRequest.current) return
          setActive(report)
          setSelected(report)
          setReports((current) => current.map((item) => item.id === report.id ? report : item))
          void loadReports()
        }} />}
    </ReportPreview>
  </div>
}
