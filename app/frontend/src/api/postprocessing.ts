import { request, type DeclaredFields } from './client'
import type { AnalysisCurvePoint, AnalysisCurveSnapshot } from './analysis'
import type * as Contract from './coreResponses.generated'

export type PostProcessingRecord = Contract.PostProcessingRecord
// The prepared-import view displays both converted records and native evaporation tasks.
type PreparedRecord = Pick<PostProcessingRecord,
  'id' | 'source_sha256' | 'record_index' | 'sample_name' | 'band_name' | 'measure_time'
  | 'frame_count' | 'ccd_count' | 'points_per_ccd' | 'ccd_indices'> & {
    ignition: Contract.FullTimeIgnition & { burn_count: number }
  }

export type PreparedTarget = {
  id: string; name: string; storage_mode: 'averaged' | 'full_interval'; method_version_id: number | null
  legacy_method_id: number | null; revision: number; updated_at: string
  records: Array<{ id: number; task_id: number; name: string; measure_time: string | null
    source_record_id: string; start_frame: number; end_frame: number
    source_task_id?: number; source_sha256?: string; source_viewer_group?: string }>
}

export type PreparedImportOptions = {
  method: { id: number | null; title: string | null; version_id: number | null }
  sources: Array<{ sha256: string; name: string; path: string | null; record_count: number }>
  acquisition_sources?: Array<{ task_id: number; name: string; record_count: number; angle_deg: number | null }>
  targets: PreparedTarget[]
  records: Array<PreparedRecord & (Pick<PostProcessingRecord, 'kind' | 'format'> | {
    kind: 'sample'; format: 'acquisition'; viewer_group: string
  })>
  saved_dispersion: { method_version_id: number; updated_at: string } | null
}

export type PreparedImportInput = {
  request_id: string; source_sha256?: string; source_task_id?: number; record_ids: string[]; target_name: string
  storage_mode: 'averaged' | 'full_interval'; start_frame: number; end_frame: number
  use_method_id: boolean; same_name_strategy: 'error' | 'replace' | 'append'
  expected_target_revision?: number; expected_method_version_id: number
}

export type PostProcessingRecalculationOptions = Contract.PostProcessingRecalculationOptions
export type RecalculationPage = {
  page?: 'results' | 'samples' | 'curves'
  before_result?: number
  before_sample?: number
  before_curve?: number
  method_version_id?: number
  calculation_profile?: string
  focus_result?: number
  focus_run?: number
}

export type RecalculationCurveDraft = Pick<AnalysisCurveSnapshot, 'fit_mode' | 'coordinate_type'> & {
  points: Array<Pick<AnalysisCurvePoint, 'point_index' | 'active' | 'adjusted_intensity'>>
}

export type RecalculationCurveDetail = Contract.RecalculationCurveDetail
export type PostProcessingInterval = Contract.PostProcessingInterval
export type PostProcessingExport = Contract.PostProcessingExport

// The history view can show either kind of receipt. Each request keeps its precise type.
type Conversion = DeclaredFields<Contract.PostProcessingConversion>
type Recalculation = DeclaredFields<Contract.PostProcessingRecalculation>
export type PostProcessingRun = Pick<Conversion | Recalculation, 'id' | 'input_sha256' | 'status' | 'report'>
  & Partial<Pick<Conversion, 'source_record_ids' | 'source_hashes' | 'sample_ids' | 'task_ids'>>
  & Partial<Pick<Recalculation, 'result' | 'result_sha256'>>

export const postprocessingApi = {
  preparedImportOptions: (token: string, source?: string) => request<PreparedImportOptions>(
    '/api/v1/postprocessing/prepared-import' + (source?.startsWith('task:')
      ? `?source_task_id=${encodeURIComponent(source.slice(5))}`
      : source ? `?source_sha256=${encodeURIComponent(source)}` : ''),
    { headers: { Authorization: `Bearer ${token}` } }),
  importPreparedRecords: (token: string, payload: PreparedImportInput) => request<{ run_id: string; reused: boolean; target: PreparedTarget }>(
    '/api/v1/postprocessing/prepared-import', { method: 'POST', headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify(payload) }),
  savePreparedDispersion: (token: string, source_sha256: string, expected_method_version_id: number) => request<{ message: string }>(
    '/api/v1/postprocessing/prepared-dispersion', { method: 'POST', headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify({ source_sha256, expected_method_version_id }) }),
  postprocessingEdtRecords: (token: string) =>
    request<Contract.PostProcessingRecords>('/api/v1/postprocessing/edt-records', {
      headers: { Authorization: `Bearer ${token}` }
    }),
  postprocessingRecalculationOptions: (token: string, page: RecalculationPage = {}) => {
    const query = new URLSearchParams()
    for (const [key, value] of Object.entries(page)) if (value != null) query.set(key, String(value))
    return request<PostProcessingRecalculationOptions>('/api/v1/postprocessing/recalculation-options' + (query.size ? '?' + query : ''), {
      headers: { Authorization: `Bearer ${token}` }
    })
  },
  postprocessingRecalculationCurve: (token: string, snapshotId: number) =>
    request<RecalculationCurveDetail>(`/api/v1/postprocessing/recalculation-curves/${snapshotId}`, {
      headers: { Authorization: `Bearer ${token}` }
    }),
  fitPostprocessingRecalculationCurve: (token: string, snapshotId: number, draft: RecalculationCurveDraft) =>
    request<RecalculationCurveDetail>(`/api/v1/postprocessing/recalculation-curves/${snapshotId}/fit`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify(draft)
    }),
  postprocessingInterval: (
    token: string,
    recordId: string,
    params: { ccd: number; startFrame: number; endFrame: number; phase?: 'burn' | 'dark' }
  ) => {
    const query = new URLSearchParams({
      ccd: String(params.ccd),
      start_frame: String(params.startFrame),
      end_frame: String(params.endFrame),
      phase: params.phase ?? 'burn'
    })
    return request<PostProcessingInterval>(
      `/api/v1/postprocessing/raw/${encodeURIComponent(recordId)}/interval?${query}`,
      { headers: { Authorization: `Bearer ${token}` } }
    )
  },
  postprocessingConversions: (token: string) =>
    request<Contract.PostProcessingConversions>('/api/v1/postprocessing/conversions', {
      headers: { Authorization: `Bearer ${token}` }
    }),
  convertPostprocessingEdt: (
    token: string,
    payload: {
      record_ids: string[]
      start_frame: number
      end_frame?: number
      target_ccd_layout_id: number
      target_ccd_indices?: number[]
      method_version_id?: number
      name?: string
    }
  ) =>
    request<Contract.PostProcessingConversion>('/api/v1/postprocessing/conversions', {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    }),
  postprocessingRecalculations: (token: string) =>
    request<Contract.PostProcessingRecalculations>('/api/v1/postprocessing/recalculations', {
      headers: { Authorization: `Bearer ${token}` }
    }),
  recalculatePostprocessing: (
    token: string,
    payload: {
      intensity_run_id?: number
      source_record_ids: string[]
      method_version_id: number
      calculation_profile: 'legacy_2_0_2' | 'modern_v1'
      curve_snapshot_ids: number[]
      curve_drafts?: Record<number, RecalculationCurveDraft>
      expected_measure_time?: string
      allow_older_method?: boolean
    }
  ) =>
    request<Contract.PostProcessingRecalculation>('/api/v1/postprocessing/recalculations', {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    }),
  exportPostprocessing: (
    token: string,
    payload: {
      record_ids: string[]
      kind: 'raw_intensity' | 'processed_intensity' | 'result_matrix'
      format: 'txt' | 'csv' | 'excel'
      output_directory: string
      filename: string
      same_name_strategy: 'suffix' | 'error' | 'overwrite'
      idempotency_key?: string
    }
  ) =>
    request<PostProcessingExport>('/api/v1/postprocessing/exports', {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    })
}
