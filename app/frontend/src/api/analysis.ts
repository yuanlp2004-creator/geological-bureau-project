import { request, requestRaw } from './client'
import type * as Contract from './coreResponses.generated'
import type { SamEncoding } from './sampleQueues'
export type CalibrationPreview = { method_version_id: number; source_key: string; save_allowed: boolean; measurement_ready: boolean; positions: Array<{
  line_id: string; line_type: string; element: string; theoretical_wavelength_nm: number; stored_wavelength_nm: number; measured_wavelength_nm: number;
  theoretical_point: number; stored_point: number; measured_point: number; ccd_index: number; found: boolean; offset_points?: number; turn_index?: number; angle_deg?: number
}> }
export type ManualAnalysisPoints = Record<string, number>
export type MeasurementCalibration = { sample_position: number; reference_source_key: string; lines_source_key: string; passes: number; manual_points?: ManualAnalysisPoints }
export const previewDailyCalibration = (token: string, runId: number, sample: number, scope: 'reference' | 'all', measurementPasses?: number) => {
  const query = new URLSearchParams({ scope })
  if (measurementPasses !== undefined) query.set('measurement_passes', String(measurementPasses))
  return request<CalibrationPreview>(`/api/v1/analyses/runs/${runId}/spectra/${sample}/calibration?${query}`, { headers: { Authorization: `Bearer ${token}` } })
}
export const saveDailyCalibration = (token: string, runId: number, sample: number, mode: 'measured' | 'theoretical' | 'stored', scope: 'reference' | 'all',
  measuredLineIds?: string[], measurementPasses?: number, manualPoints?: ManualAnalysisPoints) =>
  request<{ latest_version: number }>(`/api/v1/analyses/runs/${runId}/spectra/${sample}/calibration`, { method: 'POST',
    headers: { Authorization: `Bearer ${token}` },
    body: JSON.stringify({ mode, scope, measured_line_ids: measuredLineIds, measurement_passes: measurementPasses, manual_points: manualPoints }) })
export const exportLineTimeSeries = async (token: string, runId: number, sample: number, includeMean: boolean) =>
  (await requestRaw(`/api/v1/analyses/runs/${runId}/spectra/${sample}/time-series`, { method: 'POST', headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify({ include_mean: includeMean }) })).blob()
export type AnalysisStatus = AnalysisRun['status']
export type AnalysisSampleNumber = { name: string; repeats: number }
export type AnalysisSampleFileFormat = 'sam' | 'xlsx'
export type AnalysisOptions = Contract.CoreResponse<'GET /api/v1/analyses/options'>
export type AnalysisSampleOption = Contract.AnalysisSampleOption
export type AnalysisRepeatDefaults = Contract.AnalysisRepeatDefaults
export type AnalysisLineResult = Contract.AnalysisLineResult
export const latestMeasurementResult = (results: AnalysisLineResult[]): AnalysisLineResult | undefined =>
  results.reduce<AnalysisLineResult | undefined>((latest, result) => !latest || result.id > latest.id ? result : latest, undefined)
export type AnalysisCheckpoint = Contract.AnalysisCheckpoint
export type AnalysisQcMember = Contract.AnalysisQcMember
export type AnalysisQcGroup = Contract.AnalysisQcGroup
export type AnalysisQcSnapshot = Contract.AnalysisQcSnapshot
export type AnalysisCurvePoint = Contract.AnalysisCurvePoint
export type AnalysisCurveSnapshot = Contract.AnalysisCurveSnapshot
export type AnalysisCurveLine = Contract.AnalysisCurveLine
export type AnalysisValueRange = Pick<Contract.AnalysisMergedValue,
  'range_label' | 'range_status' | 'content_status' | 'range_limited' | 'range_min' | 'range_max'>
export type AnalysisSpectrum = {
  acquisition_sample_id?: number
  selected_line_id?: string | null
  exposure_interval?: [number, number] | null
  sample_name: string
  legacy_reference?: { line_id: string; theoretical_point: number; offset_points: number;
    coefficients: [number, number, number]; gap_points: number[]; points_per_ccd: number }
  bands: Array<{
    ccd_index: number
    turn_index?: number
    angle_deg?: number
    mean_sha256: string
    mean_points: number[]
    observation_frame_count?: number
    wavelengths_nm?: Array<number | null>
  }>
  lines: Array<{
    id: string
    element: string
    line_type?: string | null
    wavelength_nm: number
    ccd_index: number
    turn_index?: number
    angle_deg?: number
    point: number
    exposure_interval?: [number, number] | null
  }>
}
export function getAnalysisSpectrum(
  token: string,
  runId: number,
  position: number,
  lineId?: string | null,
  exposure?: { bandPosition: number; start: number; end: number }
): Promise<AnalysisSpectrum> {
  const query = new URLSearchParams()
  if (lineId) query.set('line_id', lineId)
  if (exposure) {
    query.set('band_position', String(exposure.bandPosition))
    query.set('exposure_start', String(exposure.start))
    query.set('exposure_end', String(exposure.end))
  }
  return request(`/api/v1/analyses/runs/${runId}/spectra/${position}${query.size ? `?${query}` : ''}`, {
    headers: { Authorization: `Bearer ${token}` }
  })
}

export const printAnalysisSpectrum = async (token: string, runId: number, position: number,
  payload: { ccd: number; band_position?: number; line_id: string | null; exposure_start?: number; exposure_end?: number;
    x_min: number; x_max: number; y_min: number; y_max: number }) =>
  (await requestRaw(`/api/v1/analyses/runs/${runId}/spectra/${position}/print`, { method: 'POST',
    headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify(payload) })).blob()

export type AnalysisRun = Contract.CoreResponse<'GET /api/v1/analyses/runs/{run_id}'>
export const analysisApi = {
  readAnalysisSampleNumbers: (token: string, bytes: Uint8Array, encoding?: SamEncoding, format: AnalysisSampleFileFormat = 'sam') =>
    request<{ entries: AnalysisSampleNumber[] }>('/api/v1/analyses/sample-numbers/read', {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify({ content_base64: btoa(Array.from(bytes, byte => String.fromCharCode(byte)).join('')), encoding, format }),
    }),
  writeAnalysisSampleNumbers: async (token: string, entries: AnalysisSampleNumber[], format: AnalysisSampleFileFormat = 'sam') =>
    (await requestRaw('/api/v1/analyses/sample-numbers/write', {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify({ entries, format }),
    })).blob(),

  importLegacyAnalysisSources: (token: string, ids: number[], methodVersionId: number) =>
    request<Contract.CoreResponse<'POST /api/v1/analyses/legacy-sources'>>(
      `/api/v1/analyses/legacy-sources?method_version_id=${methodVersionId}`,
      {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}` },
        body: JSON.stringify(ids)
      }
    ),
  analysisOptions: (token: string) =>
    request<AnalysisOptions>('/api/v1/analyses/options', { headers: { Authorization: `Bearer ${token}` } }),
  analysisRuns: (token: string) =>
    request<AnalysisRun[]>('/api/v1/analyses/runs', { headers: { Authorization: `Bearer ${token}` } }),
  createAnalysisRun: (token: string, payload: Record<string, unknown>) =>
    request<AnalysisRun>('/api/v1/analyses/runs', {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    }),
  analysisRun: (token: string, runId: number) =>
    request<AnalysisRun>(`/api/v1/analyses/runs/${runId}`, { headers: { Authorization: `Bearer ${token}` } }),
  startAnalysisRun: (token: string, runId: number, calibration: MeasurementCalibration) =>
    request<AnalysisRun>(`/api/v1/analyses/runs/${runId}/start`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify({ calibration })
    }),
  stepAnalysisRun: (token: string, runId: number) =>
    request<AnalysisRun>(`/api/v1/analyses/runs/${runId}/step`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` }
    }),
  interveneAnalysisRun: (
    token: string,
    runId: number,
    payload: { action: 'accept' | 'discard'; adjusted_position?: number | null; reason: string }
  ) =>
    request<AnalysisRun>(`/api/v1/analyses/runs/${runId}/intervene`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    }),
  cancelAnalysisRun: (token: string, runId: number) =>
    request<AnalysisRun>(`/api/v1/analyses/runs/${runId}/cancel`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` }
    }),
  recalculateAnalysisQuality: (token: string, runId: number) =>
    request<AnalysisRun>(`/api/v1/analyses/runs/${runId}/quality/recalculate`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` }
    }),
  decideAnalysisQuality: (
    token: string,
    runId: number,
    payload: {
      acquisition_task_id: number
      sample_group_position?: number
      qc_snapshot_id?: number
      line_id: string
      action: 'accept' | 'exclude' | 'restore'
      line_result_id?: number | null
      reason: string
    }
  ) =>
    request<AnalysisRun>(`/api/v1/analyses/runs/${runId}/quality/decisions`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    }),
  analysisCurveAction: (token: string, runId: number, lineId: string, payload: Record<string, unknown>) =>
    request<AnalysisRun>(`/api/v1/analyses/runs/${runId}/curves/${encodeURIComponent(lineId)}/actions`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    }),
  fitAnalysisCurve: (token: string, runId: number, lineId: string, payload: Record<string, unknown>) =>
    request<AnalysisRun>(`/api/v1/analyses/runs/${runId}/curves/${encodeURIComponent(lineId)}/fit`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    }),
  publishAnalysisCurve: (
    token: string,
    runId: number,
    lineId: string,
    curveSnapshotId: number,
    reason: string
  ) =>
    request<AnalysisRun>(`/api/v1/analyses/runs/${runId}/curves/${encodeURIComponent(lineId)}/publish`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify({ curve_snapshot_id: curveSnapshotId, reason })
    }),
  mergeAnalysisResults: (token: string, runId: number, reason: string) =>
    request<AnalysisRun>(`/api/v1/analyses/runs/${runId}/results/merge`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify({ reason })
    }),
  analysisCurvePreview: async (
    token: string,
    runId: number,
    curveSnapshotId: number,
    mode: 'image' | 'text'
  ) => {
    const response = await requestRaw(
      `/api/v1/analyses/runs/${runId}/curves/${curveSnapshotId}/preview?mode=${mode}`,
      {
        headers: { Authorization: `Bearer ${token}` }
      }
    )

    return response.text()
  },
  printAnalysisCurve: async (
    token: string,
    runId: number,
    curveSnapshotId: number,
    mode: 'image' | 'text'
  ) => {
    const response = await requestRaw(
      `/api/v1/analyses/runs/${runId}/curves/${curveSnapshotId}/print?mode=${mode}`,
      {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}` }
      }
    )

    return {
      blob: await response.blob(),
      jobId: Number(response.headers.get('X-Print-Job-Id')),
      sha256: response.headers.get('X-Content-SHA256') ?? ''
    }
  }
}
