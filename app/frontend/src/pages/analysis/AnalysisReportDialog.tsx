import { useEffect, useLayoutEffect, useRef, useState, type FormEvent } from 'react'
import { Download, Printer, RefreshCw } from 'lucide-react'
import { api, ApiError, saveFile, type AnalysisRun, type PrinterOption, type Report, type ReportExport } from '../../api'
import { PreviewFrame } from '../../components/PreviewFrame'
import { reportStatusLabel, runReportOutput } from '../reports/reportPreviewActions'
import { ViewerDialog } from '../spectra/ViewerDialog'
import { hasCurrentMergedResults } from './standardCurveModel'
import { analysisReportNumber, matchesAnalysisReport } from './analysisReport'

type Props = {
  token: string
  run: AnalysisRun
  canWrite: boolean
  canExport: boolean
  onClose: () => void
  onToast: (message: string) => void
}

function uncertain(error: unknown) {
  return !(error instanceof ApiError) || error.code === 'request_outcome_unknown' || error.status >= 500
}

export function AnalysisReportDialog({ token, run, canWrite, canExport, onClose, onToast }: Props) {
  const [number, setNumber] = useState(() => analysisReportNumber(run))
  const [save, setSave] = useState(canWrite)
  const [print, setPrint] = useState(canWrite && canExport)
  const [report, setReport] = useState<Report>()
  const [preview, setPreview] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [unknown, setUnknown] = useState(false)
  const submitting = useRef(false)
  const mounted = useRef(false)
  const numberInput = useRef<HTMLInputElement>(null)
  useEffect(() => {
    // Focus after ViewerDialog.showModal(), which otherwise focuses its close button.
    numberInput.current?.focus()
    numberInput.current?.select()
  }, [])
  useLayoutEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  const current = () => mounted.current
  const close = () => { if (!submitting.current) onClose() }
  const perform = async (operation: () => Promise<void>) => {
    if (submitting.current || !current()) return
    submitting.current = true
    setBusy(true)
    setError('')
    try {
      await operation()
    } catch (failure) {
      if (current()) setError(failure instanceof Error ? failure.message : String(failure || '报告操作失败'))
    } finally {
      submitting.current = false
      if (current()) setBusy(false)
    }
  }

  const prepare = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!canWrite || unknown) return
    if (!save && !print) return close()
    void perform(async () => {
      const reportNumber = number.trim() || analysisReportNumber(run)
      const stale = '分析结果已变化，请重新打开当前批次并检查合并结果。'
      if (!hasCurrentMergedResults(run)) throw new Error(stale)
      let next = report
      if (!next) {
        // Reopening the same merge should reuse its report. Other batches or
        // revised results with the same number receive a new server version.
        const [recent] = await api.reports(token, { reportNumber, singleRunId: run.id, limit: 1 })
        if (!current()) return
        if (recent?.report_number === reportNumber && recent.source_run_ids.length === 1 && recent.source_run_ids[0] === run.id) {
          const existing = await api.report(token, recent.id)
          if (existing.id === recent.id && existing.report_number === reportNumber && matchesAnalysisReport(existing, run)) next = existing
        }
        if (!current()) return
        if (!next) {
          try {
            next = await api.createReport(token, {
              analysis_run_ids: [run.id], template_key: 'analysis-standard', report_number: reportNumber,
              arrangement: 'standard', table_layout: 'legacy_matrix', filters: {},
            })
          } catch (failure) {
            if (current() && uncertain(failure)) setUnknown(true)
            throw failure
          }
        }
        if (!current()) return
        if (!matchesAnalysisReport(next, run)) {
          setUnknown(true)
          throw new Error(stale)
        }
        // Keep the exact receipt across preview failures. Retrying the GET
        // must not create or confirm another version.
        setReport(next)
      }
      const html = await api.reportPreview(token, next.id)
      if (current()) setPreview(html)
    })
  }

  if (report && preview) {
    const title = `${report.report_number} v${report.version} · 报告预览`
    return <ViewerDialog title={title} onClose={close} closeDisabled={busy}>
      <div className="analysis-report-preview" aria-busy={busy}>
        <PreviewFrame fit="report" title={title} srcDoc={preview} />
        {error && <p className="auth-error" role="alert">{error}</p>}
        <ReportActions token={token} report={report} save={save} print={print}
          canWrite={canWrite} canExport={canExport} busy={busy} current={current} perform={perform}
          onConfirmed={setReport} onClose={onClose} onToast={onToast} />
      </div>
    </ViewerDialog>
  }
  return <ViewerDialog title="打印报告" onClose={close} closeDisabled={busy}>
    <form className="analysis-report-dialog" onSubmit={prepare} aria-busy={busy}>
      <div className="viewer-dialog-fields">
        <label>报告编号
          <input ref={numberInput} value={number} maxLength={40} placeholder={analysisReportNumber(run)}
            disabled={busy || !canWrite || !!report || unknown} onChange={event => setNumber(event.target.value)} />
        </label>
      </div>
      <div className="analysis-report-choices">
        <label className="checkbox-row">
          <input type="checkbox" checked={print} disabled={busy || !canWrite || !canExport || unknown}
            onChange={event => setPrint(event.target.checked)} />打印报告
        </label>
        <label className="checkbox-row">
          <input type="checkbox" checked={save} disabled={busy || !canWrite || unknown}
            onChange={event => setSave(event.target.checked)} />保存报告
        </label>
      </div>
      {!canWrite ? <p>当前账户没有新建报告权限。</p>
        : !canExport ? <p>仅可保存报告版本，当前账户没有导出或打印权限。</p>
        : print && !save && <p>打印需要保留报告版本，不另存文件。</p>}
      {error && <p className="auth-error" role="alert">{error}</p>}
      {unknown && <p>请先在「打印与导出」中核对报告版本。</p>}
      <div className="viewer-dialog-actions">
        <button type="button" className="secondary-button" disabled={busy} onClick={close}>取消</button>
        <button type="submit" className="primary-button" disabled={busy || !canWrite || unknown}>
          {busy ? '正在准备…' : report ? '重试预览' : '确定'}
        </button>
      </div>
    </form>
  </ViewerDialog>
}

type OutputProps = Omit<Props, 'run'> & {
  report: Report
  save: boolean
  print: boolean
  busy: boolean
  current: () => boolean
  perform: (operation: () => Promise<void>) => Promise<void>
  onConfirmed: (report: Report) => void
}

function ReportActions({ token, report, save, print, canWrite, canExport, busy, current, perform,
  onConfirmed, onClose, onToast }: OutputProps) {
  const [printers, setPrinters] = useState<PrinterOption[] | null>()
  const [printer, setPrinter] = useState('')
  const [format, setFormat] = useState<'pdf' | 'excel'>('pdf')
  const [saved, setSaved] = useState(false)
  const [printed, setPrinted] = useState(false)
  const [checkQueue, setCheckQueue] = useState(false)
  const prepared = useRef<ReportExport | null>(null)
  useEffect(() => {
    if (!print || !canExport || printers !== undefined) return
    let live = true
    void api.reportPrinters(token).then(({ printers: items }) => {
      if (!live) return
      setPrinters(items)
      setPrinter((items.find(item => item.default) ?? items[0])?.name ?? '')
    }, () => { if (live) setPrinters(null) })
    return () => { live = false }
  }, [token, print, canExport, printers])

  const draft = report.status === 'draft'
  const confirm = async () => {
    const confirmed = await api.confirmReport(token, report.id)
    if (confirmed.id !== report.id || confirmed.model_sha256 !== report.model_sha256
      || !['confirmed', 'published'].includes(confirmed.status)) throw new Error('报告版本已变化，请重新预览。')
    if (current()) onConfirmed(confirmed)
  }
  const output = (printing: boolean) => perform(async () => {
    if (!canWrite || (printing ? !print || !printer || printed || checkQueue : !save || saved)) return
    if (!canExport) {
      if (printing) return
      if (draft) await confirm()
    } else {
      const receipt = await runReportOutput({
        status: report.status, canWrite, canExport, isCurrent: current, confirm,
        output: async () => {
          if (!printing && prepared.current?.format === format) return prepared.current
          try {
            const result = await api.exportReport(token, report.id, {
              format: printing ? 'print' : format, download: !printing,
              printer_name: printing ? printer : undefined, same_name_strategy: 'suffix',
            })
            if (result.report_id !== report.id || result.format !== (printing ? 'print' : format)
              || (printing && result.status !== 'completed')) throw new Error('未收到本次报告输出确认。')
            return result
          } catch (failure) {
            if (printing && current() && uncertain(failure)) setCheckQueue(true)
            throw failure
          }
        },
      })
      if (!receipt) return
      if (!printing) {
        if (!receipt.content_base64 || !receipt.filename) throw new Error('未生成报告文件。')
        const bytes = Uint8Array.from(atob(receipt.content_base64), char => char.charCodeAt(0))
        prepared.current = receipt
        const name = receipt.filename.replace(/[<>:"/\\|?*\x00-\x1f]/g, '_')
        const path = await saveFile(new Blob([bytes], { type: receipt.media_type }), name, current)
        if (!path) {
          if (current()) onToast('已取消文件保存，报告版本已保留')
          return
        }
      }
    }
    if (!current()) return
    if (printing) setPrinted(true)
    else setSaved(true)
    onToast(printing ? `打印任务已提交到 Windows 队列 · ${printer}` : `报告 ${report.report_number} v${report.version} 已保存`)
    if (printing ? !save || saved : !print || printed) onClose()
  })

  return <div className="analysis-report-actions">
    <span>{reportStatusLabel(report.status)}</span>
    {save && canExport && <label className="field"><span>保存格式</span>
      <select disabled={busy || saved} value={format} onChange={event => setFormat(event.target.value as typeof format)}>
        <option value="pdf">PDF</option><option value="excel">Excel</option>
      </select></label>}
    {print && <label className="field"><span>Windows 打印机</span>
      <select disabled={busy || printed || checkQueue || !printers?.length} value={printer} onChange={event => setPrinter(event.target.value)}>
        {!printers?.length && <option value="">{printers === null ? '无法读取打印机' : printers ? '未检测到系统打印机' : '正在读取打印机…'}</option>}
        {printers?.map(item => <option key={item.name} value={item.name}>{item.display_name}</option>)}
      </select></label>}
    {print && printers !== undefined && !printers?.length &&
      <button type="button" className="secondary-button" disabled={busy} onClick={() => setPrinters(undefined)}>
        <RefreshCw size={15}/>重读打印机
      </button>}
    <div className="viewer-dialog-actions">
      <button type="button" disabled={busy} className="secondary-button" onClick={onClose}>关闭</button>
      {save && <button type="button" className="primary-button" disabled={busy || saved || !canWrite} onClick={() => void output(false)}>
        <Download size={15}/>{saved ? '已保存' : draft ? '确认并保存' : '保存'}
      </button>}
      {print && <button type="button" className="secondary-button" disabled={busy || !printer || !canExport || printed || checkQueue} onClick={() => void output(true)}>
        <Printer size={15}/>{printed ? '已提交打印' : draft ? '确认并打印' : '打印'}
      </button>}
    </div>
    {checkQueue && <p role="alert">请核对 Windows 打印队列，避免重复打印。</p>}
  </div>
}
