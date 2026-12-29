import { request } from './client'
import { connectionTestTimeoutMs } from './devices'
import type * as Contract from './coreResponses.generated'
import type { SampleQueue, SampleQueueItem } from './sampleQueues'
import type { SpectralLine } from './methods'
import type { SpectrumPointFrames } from './spectrumViewer'
export type SampleAcquisitionContext = {
  method: { id: number; version: number; name: string }
  profile: { id: number; name: string; transport: 'serial' | 'simulator' }
  position_controlled?: boolean
  queue: { id: number; name: string; name_length: 10 | 12 | 20 }
  item: { id: number; name: string; repeats: number }
}
export type PreliminaryCaptureCreate = import('./system').PreliminaryConditions & { name: string; save_conditions: boolean }
export type AcquisitionTask = Contract.CoreResponse<'GET /api/v1/acquisitions/tasks/{task_id}'>
export type AcquisitionState = AcquisitionTask['status']
export type AcquisitionSample = Contract.AcquisitionSampleResponse
export type AcquisitionMessage = Contract.AcquisitionMessageResponse
export type CaptureTurn = Contract.CaptureTurnResponse
export type CaptureTurnPage = Contract.CaptureTurnPageResponse

export type AcquisitionIntervention = { action: 'retry' | 'accept' | 'stop'; reason: string }
export type AcquisitionMonitoringOptions = {
  anomaly_policy?: 'warn' | 'stop' | 'manual'
  retry_limit?: number
  thresholds?: Record<string, number> | null
  search_radius_points?: number | null
}
export type AcquisitionMonitoring = Contract.AcquisitionMonitoringSummary
export type CaptureObservationSource = { turn_index: number; repeat_index: number; ccd_index: number;
  frame_index?: number; frame_sha256?: string }
export type CapturePointSource = Pick<CaptureObservationSource, 'turn_index' | 'repeat_index'> & { taskId: number }
export type CaptureObservationLine = SpectralLine & { ccd_index: number; point_index: number; observation_interval: [number, number] | null }
export type CaptureObservationLines = { lines: CaptureObservationLine[]; reference_offset: number;
  saved_positions?: Record<string, number>;
  inherited_from_sample_id?: number;
  geometry: { points_per_ccd: number; gap_points: number[]; ws_cof: number[] } | null }


export type AcquisitionFrame = {
  id: number
  task_id: number
  sample_id: number
  repeat_index: number
  phase: 'burn' | 'dark'
  frame_index: number
  ccd_index: number
  points_count: number
  points?: number[]
  dtype: 'uint16'
  endianness: 'little'
  points_sha256: string | null
  raw_transfer_sha256: string | null
  raw_byte_length: number
  headers_json: string
  virtual_time_ms: number
  peak_value: number | null
  peak_position: number | null
  integral_value: number | null
  interval_label: string | null
  damaged: boolean
  damage_code: string | null
  damage_message: string | null
  captured_at: string
}
export type AcquisitionOptions = {
  preliminary_defaults?: { evaporation: import('./system').PreliminaryConditions; dispersion: import('./system').PreliminaryConditions }
  task_kinds: Array<'evaporation' | 'sample'>
  sample_kinds: AcquisitionSample['sample_kind'][]
  storage_modes: Array<'averaged' | 'full_interval'>
  states: AcquisitionState[]
  profiles: Array<{
    id: number
    name: string
    transport: string
    ccd_indices: number[]
    points_per_ccd: number
  }>
  layouts: Array<{
    id: number
    name: string
    frame_count: number
    ccds_per_frame: number
    points_per_ccd: number
    ccd_indices: number[]
  }>
  methods: Array<{ method_id: number; method_version: number; name: string; conditions?: import('./methods').MethodConditions }>
  queues: SampleQueue[]
}
export type AcquisitionAnalysis = {
  task_id: number
  repeat_index: number
  points_per_ccd: number
  curves: AcquisitionFrame[]
  intervals: Array<
    Record<string, unknown> & {
      label: string
      stats: Array<Record<string, unknown> & { ccd_index: number; point_mean: number[] }>
    }
  >
}
export type SampleChange = {
  sample_ids: number[]
  original_sample_ids?: number[]
  remove_id?: number
  analysis_run_id?: number
}

export const acquisitionApi = {
  manageSamples: (token: string, payload: SampleChange) =>
    request<{ run_id: number | null }>('/api/v1/acquisitions/samples/manage', {
      method: 'POST', headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify(payload)
    }),
  createEvaporationSession: (token: string, payload: PreliminaryCaptureCreate) => request<AcquisitionTask>('/api/v1/acquisitions/evaporation-sessions', {
    method: 'POST', timeoutMs: connectionTestTimeoutMs, headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify(payload) }),
  sampleContext: (token: string) => request<SampleAcquisitionContext>('/api/v1/acquisitions/sample-context', { headers: { Authorization: `Bearer ${token}` } }),
  createSampleSession: (token: string, name: string, monitoring?: AcquisitionMonitoringOptions,
    confirmedExistingTaskId?: number, unnamed = false, replaceManifestSha256?: string) =>
    request<AcquisitionTask>('/api/v1/acquisitions/sample-sessions', {
      method: 'POST', timeoutMs: connectionTestTimeoutMs, headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify({
        name, ...monitoring, confirmed_existing_task_id: confirmedExistingTaskId, naming_mode: unnamed ? 'post' : undefined,
        replace_manifest_sha256: replaceManifestSha256
      }) }),
  saveEvaporationDefaults: (token: string, payload: import('./system').PreliminaryConditions) =>
    request<import('./system').PreliminaryConditions>('/api/v1/acquisitions/defaults', {
      method: 'PUT', headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify(payload)
    }),
  acquisitionMeasurements: (token: string, taskId: number) =>
    request<AcquisitionMeasurements>(`/api/v1/acquisitions/tasks/${taskId}/measurements`, {
      headers: { Authorization: `Bearer ${token}` }
    }),
  acquisitionObservationLines: (token: string, taskId: number, turn: number, signal: AbortSignal, repeat?: number) =>
    request<CaptureObservationLines>(`/api/v1/acquisitions/tasks/${taskId}/observation-lines?turn_index=${turn}${repeat == null ? '' : `&repeat_index=${repeat}`}`, {
      headers: { Authorization: `Bearer ${token}` }, signal,
    }),
  saveAcquisitionPositions: (token: string, taskId: number, turn: number, repeat: number,
    positions: Record<string, number>, previousPositions: Record<string, number>, signal: AbortSignal) =>
    request<{ positions: Record<string, number> }>(`/api/v1/acquisitions/tasks/${taskId}/saved-positions`, {
      method: 'PUT', headers: { Authorization: `Bearer ${token}` }, signal,
      body: JSON.stringify({ turn_index: turn, repeat_index: repeat, positions, previous_positions: previousPositions }),
    }),
  acquisitionObservationBand: (token: string, taskId: number, source: CaptureObservationSource, start: number, end: number, signal: AbortSignal) => {
    const query = new URLSearchParams({ turn_index: String(source.turn_index), repeat_index: String(source.repeat_index),
      ccd_index: String(source.ccd_index), start: String(start), end: String(end) })
    return request<{ points: number[] }>(`/api/v1/acquisitions/tasks/${taskId}/observation-band?${query}`, {
      headers: { Authorization: `Bearer ${token}` }, signal,
    })
  },
  calibrateAcquisitionObservation: (token: string, taskId: number, payload: CaptureObservationSource & {
    scope: 'reference' | 'all'; interval?: [number, number]; prior_positions: Record<string, number>
  }, signal: AbortSignal) => request<{ positions: Array<{ id: string; point: number; found: boolean | null }> }>(
    `/api/v1/acquisitions/tasks/${taskId}/observation-calibration`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify(payload), signal,
    }),
  discardAcquisitionSample: (token: string, taskId: number, reason: string) =>
    request<AcquisitionTask>(`/api/v1/acquisitions/tasks/${taskId}/discard`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify({ reason })
    }),
  acquisitionOptions: (token: string, signal?: AbortSignal) =>
    request<AcquisitionOptions>('/api/v1/acquisitions/options', {
      headers: { Authorization: `Bearer ${token}` }, signal
    }),
  acquisitionTasks: (token: string, taskKind?: AcquisitionTask['task_kind'], includeDiscarded = true,
    page?: { limit: number; offset: number; search?: string; sampleSessionId?: string; groupByQueue?: boolean; queueId?: number; signal?: AbortSignal }) => {
    const params = new URLSearchParams()
    if (taskKind) params.set('task_kind', taskKind)
    if (!includeDiscarded) params.set('include_discarded', 'false')
    if (page) {
      params.set('limit', String(page.limit))
      params.set('offset', String(page.offset))
      if (page.search) params.set('search', page.search)
      if (page.sampleSessionId) params.set('sample_session_id', page.sampleSessionId)
      else if (page.queueId != null) params.set('queue_id', String(page.queueId))
      else if (page.groupByQueue) params.set('group_by_queue', 'true')
    }
    return request<AcquisitionTask[]>(`/api/v1/acquisitions/tasks${params.size ? `?${params}` : ''}`, {
      headers: { Authorization: `Bearer ${token}` }, signal: page?.signal
    })
  },
  deleteAcquisitionTask: (token: string, taskId: number) =>
    request<void>(`/api/v1/acquisitions/tasks/${taskId}`, {
      method: 'DELETE',
      headers: { Authorization: `Bearer ${token}` }
    }),
  nextUnnamedSample: (token: string, taskId: number, clearedAfterTaskId?: number) =>
    request<AcquisitionTask>(`/api/v1/acquisitions/tasks/${taskId}/next-unnamed${clearedAfterTaskId ? `?cleared_after_task_id=${clearedAfterTaskId}` : ''}`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}` }
    }),
  createAcquisitionTask: (token: string, payload: Record<string, unknown>) =>
    request<AcquisitionTask>('/api/v1/acquisitions/tasks', {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    }),
  prepareQueuedSample: (token: string, taskId: number, item: SampleQueueItem) =>
    request<AcquisitionTask>(`/api/v1/acquisitions/tasks/${taskId}/queue-sample`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify({ queue_id: item.queue_id, queue_item_id: item.id,
        sample_name: item.post_name || item.pre_name, repeat_count: item.repeats })
    }),
  retestAcquisitionTask: (token: string, taskId: number) =>
    request<AcquisitionTask>(`/api/v1/acquisitions/tasks/${taskId}/retest`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}` }
    }),
  nextEvaporationBand: (token: string, taskId: number, bandName: string) =>
    request<AcquisitionTask>(`/api/v1/acquisitions/tasks/${taskId}/next-band?${new URLSearchParams({ band_name: bandName })}`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}` }
    }),
  acquisitionTask: (token: string, taskId: number, includePoints = false) =>
    request<AcquisitionTask>(
      `/api/v1/acquisitions/tasks/${taskId}${includePoints ? '?include_points=true' : ''}`,
      {
        headers: { Authorization: `Bearer ${token}` }
      }
    ),
  startAcquisitionTask: (token: string, taskId: number, turnIndex?: number, singleTurn = false, continuous = false, bandName?: string) => {
    const query = new URLSearchParams()
    if (turnIndex !== undefined) {
      query.set('turn_index', String(turnIndex))
      query.set('single_turn', String(singleTurn))
    }
    if (continuous) query.set('continuous', 'true')
    if (bandName !== undefined) query.set('band_name', bandName)
    return request<AcquisitionTask>(`/api/v1/acquisitions/tasks/${taskId}/start${query.size ? `?${query}` : ''}`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` }
    })
  },
  stepAcquisitionTask: (token: string, taskId: number) =>
    request<AcquisitionTask>(`/api/v1/acquisitions/tasks/${taskId}/step?single_repeat=true`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` }
    }),
  preheatAcquisitionTask: (token: string, taskId: number, turnIndex?: number) =>
    request<AcquisitionTask>(`/api/v1/acquisitions/tasks/${taskId}/preheat${turnIndex === undefined ? '' : `?turn_index=${turnIndex}`}`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}` }
    }),
  pauseAcquisitionTask: (token: string, taskId: number) =>
    request<AcquisitionTask>(`/api/v1/acquisitions/tasks/${taskId}/pause`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` }
    }),
  resumeAcquisitionTask: (token: string, taskId: number) =>
    request<AcquisitionTask>(`/api/v1/acquisitions/tasks/${taskId}/resume`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` }
    }),
  stopAcquisitionTask: (token: string, taskId: number) =>
    request<AcquisitionTask>(`/api/v1/acquisitions/tasks/${taskId}/stop`, {
      method: 'POST',
      timeoutMs: 70000,
      headers: { Authorization: `Bearer ${token}` }
    }),

  interveneAcquisitionTask: (token: string, taskId: number, payload: AcquisitionIntervention) =>
    request<Contract.AcquisitionInterventionResponse>(`/api/v1/acquisitions/tasks/${taskId}/intervene`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify(payload)
    }),
  acquisitionFrames: (token: string, taskId: number, params = '') =>
    request<AcquisitionFrame[]>(`/api/v1/acquisitions/tasks/${taskId}/frames${params}`, {
      headers: { Authorization: `Bearer ${token}` }
    }),
  acquisitionPointFrames: (token: string, source: CapturePointSource, ccd: number, signal?: AbortSignal) =>
    request<SpectrumPointFrames>(`/api/v1/acquisitions/tasks/${source.taskId}/observation-point-frames?${new URLSearchParams({
      turn_index: String(source.turn_index), repeat_index: String(source.repeat_index), ccd_index: String(ccd),
    })}`, { headers: { Authorization: `Bearer ${token}` }, signal }),
  markAcquisitionInterval: (
    token: string,
    taskId: number,
    payload: { repeat_index: number; label: string; start_frame_index: number; end_frame_index: number }
  ) =>
    request<AcquisitionAnalysis>(`/api/v1/acquisitions/tasks/${taskId}/intervals`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    }),
  acquisitionAnalysis: (token: string, taskId: number, repeatIndex?: number) =>
    request<AcquisitionAnalysis>(
      `/api/v1/acquisitions/tasks/${taskId}/analysis${repeatIndex === undefined ? '' : `?repeat_index=${repeatIndex}`}`,
      { headers: { Authorization: `Bearer ${token}` } }
    ),
  acquisitionBands: (token: string, sampleId: number, includePoints = false) =>
    request<Array<{ id: number; sample_id: number; ccd_index: number; turn_index?: number; angle_deg?: number; mean_points?: number[]; mean_sha256: string; can_adjust_exposure?: boolean }>>(
      `/api/v1/acquisitions/samples/${sampleId}/bands${includePoints ? '?include_points=true' : ''}`,
      { headers: { Authorization: `Bearer ${token}` } }
    ),
  renameAcquisitionSample: (
    token: string,
    taskId: number,
    sampleId: number,
    postName: string,
    nameLength?: 12 | 20
  ) =>
    request<AcquisitionTask>(`/api/v1/acquisitions/tasks/${taskId}/samples/${sampleId}/rename`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify({ post_name: postName, name_length: nameLength })
    })
}
export type AcquisitionMeasurements = {
  task_id: number
  method_version_id: number | null
  calculation_profile?: string
  message: string
  provisional: boolean
  rows: Array<{
    sample_id: number
    sample_name: string
    repeat_index: number
    line_id: string
    element: string
    wavelength_nm: number
    complete: boolean
    message: string
    unit: string
    decimal_places?: number
    peak_position?: number
    peak_height?: number
    background?: number
    net_signal?: number
    quantitative_signal?: number
    burn_count?: number
    dark_count?: number
    concentration: number | null
    curve_snapshot_id: number | null
  }>
}
