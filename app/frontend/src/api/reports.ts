import { request, requestRaw, type DeclaredFields } from './client'
import type * as Contract from './coreResponses.generated'
import type { AnalysisValueRange } from './analysis'
import type { PrinterOption } from './methods'

export type LegacyReportSource = DeclaredFields<Contract.ReportSourceResponse>

export type ReportTemplate = {
  id: number
  key: string
  name: string
  version: number
  schema: Record<string, unknown>
  enabled: boolean
}

export type ReportRow =
  | DeclaredFields<Contract.LegacyDatReportRow>
  | (DeclaredFields<Contract.AnalysisReportRow> & AnalysisValueRange)

export type ReportSummary = DeclaredFields<Contract.ReportSummaryResponse>
export type Report = Omit<DeclaredFields<Contract.ReportResponse>, 'model'> & {
  model: Omit<DeclaredFields<Contract.ReportModelResponse>, 'rows'> & { rows: ReportRow[] }
}
export type ReportExport = DeclaredFields<Contract.ReportExportResponse>

export const reportsApi = {
  legacyReportSources: (token: string) => request<LegacyReportSource[]>('/api/v1/reports/legacy-sources', { headers: { Authorization: `Bearer ${token}` } }),
  reportTemplates: (token: string) =>
    request<ReportTemplate[]>('/api/v1/reports/templates', { headers: { Authorization: `Bearer ${token}` } }),
  reportPrinters: (token: string) =>
    request<{ printers: PrinterOption[] }>('/api/v1/reports/printers', {
      headers: { Authorization: `Bearer ${token}` }
    }),
  reports: (token: string, options: { beforeId?: number; limit?: number; reportNumber?: string; singleRunId?: number } = {}) => {
    const query = new URLSearchParams()
    if (options.limit) query.set('limit', String(options.limit))
    if (options.beforeId) query.set('before_id', String(options.beforeId))
    if (options.reportNumber) query.set('report_number', options.reportNumber)
    if (options.singleRunId) query.set('single_run_id', String(options.singleRunId))
    return request<ReportSummary[]>(`/api/v1/reports${query.size ? '?' + query : ''}`, { headers: { Authorization: `Bearer ${token}` } })
  },
  report: (token: string, reportId: number) =>
    request<Report>(`/api/v1/reports/${reportId}`, { headers: { Authorization: `Bearer ${token}` } }),
  createReport: (
    token: string,
    payload: {
      analysis_run_ids: number[]
      legacy_result_ids?: number[]
      legacy_unit?: string
      template_key: string
      report_number?: string
      arrangement: 'standard' | 'exchange'
      table_layout?: 'legacy_matrix' | 'detail'
      filters: Record<string, unknown>
    }
  ) =>
    request<Report>('/api/v1/reports', {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    }),
  reportPreview: async (token: string, reportId: number) =>
    (await requestRaw(`/api/v1/reports/${reportId}/preview`, { headers: { Authorization: `Bearer ${token}` } })).text(),
  confirmReport: (token: string, reportId: number) =>
    request<Report>(`/api/v1/reports/${reportId}/confirm`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` }
    }),
  exportReport: (
    token: string,
    reportId: number,
    payload: {
      format: 'txt' | 'csv' | 'excel' | 'pdf' | 'print'
      download?: boolean
      output_directory?: string
      filename?: string
      printer_name?: string
      same_name_strategy: 'suffix' | 'error' | 'overwrite'
    }
  ) =>
    request<ReportExport>(`/api/v1/reports/${reportId}/exports`, {
      timeoutMs: payload.format === 'print' ? 300000 : 8000,
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    })
}
