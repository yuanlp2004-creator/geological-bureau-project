import { runPageAction } from '../../layout/runPageAction'
import { api, ApiError, type Report, type PrinterOption } from '../../api'
import { PrintExportPanel, type OutputFormat } from '../../components/PrintExportPanel'
import { reportOutputAllowed, runReportOutput } from './reportPreviewActions'

export function ReportExportPanel({ token, report, printers, canWrite, canExport, pending, isCurrent, run, onConfirmed, closePreview, onToast }: {
  token: string; report: Report; printers: PrinterOption[]; canWrite: boolean; canExport: boolean; pending: boolean
  isCurrent: () => boolean; run: (action: () => Promise<void>) => Promise<void>
  onConfirmed: (report: Report) => void; closePreview: () => void; onToast: (message: string) => void
}) {
  const confirm = async () => {
    try {
      const confirmed = await api.confirmReport(token, report.id)
      if (isCurrent()) onConfirmed(confirmed)
    } catch (error) {
      if (isCurrent() && error instanceof ApiError && error.code === 'report_results_stale') {
        // A review in another window can invalidate an already open preview.
        closePreview()
        onToast(error.message)
      }
      throw error
    }
  }
  const execute = async (format: OutputFormat, printer: string) => (await runReportOutput({
    status: report.status, canWrite, canExport, isCurrent,
    confirm,
    output: async () => {
      const result = await api.exportReport(token, report.id, { format, download: format !== 'print',
        printer_name: format === 'print' ? printer : undefined, same_name_strategy: 'suffix' })
      return {
        files: result.content_base64 && result.filename ? [{ filename: result.filename, content_base64: result.content_base64, media_type: result.media_type }] : [],
        print_job: format === 'print' ? { status: result.dispatch_status ?? 'unknown' } : undefined,
      }
    },
  })) ?? {}
  const allowed = reportOutputAllowed(report.status, canWrite, canExport)
  if (!canExport) {
    if (!canWrite || report.status !== 'draft') return null
    return <div className="report-preview-output">
      <button className="primary-button" disabled={pending} onClick={() => void run(() => {
        if (!isCurrent()) return Promise.resolve()
        return runPageAction(onToast, '报告确认失败', confirm, () => onToast('报告已确认'), { isCurrent })
      })}>确认报告</button>
    </div>
  }
  return <div className="report-preview-output">
    {report.status === 'draft' && canExport && !canWrite && <p className="field-hint">草稿需由具有报告写入权限的用户确认后才能输出。</p>}
    <PrintExportPanel inPreview confirmBeforeOutput={report.status === 'draft'} printers={printers}
      canPrint={allowed} disabled={pending || !allowed} execute={execute} isCurrent={isCurrent} runOperation={run} onToast={onToast} />
  </div>
}
