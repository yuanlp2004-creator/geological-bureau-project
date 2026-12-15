import { request, requestRaw, type DeclaredFields } from './client'
import type * as Contract from './coreResponses.generated'
import { connectionTestTimeoutMs } from './devices'
import type { SpectrumPrintOptions } from './spectrumViewer'

export type DispersionTask = DeclaredFields<Contract.CoreResponse<'GET /api/v1/dispersion/tasks/{task_id}'>>
export type DispersionState = DispersionTask['status']
export type DispersionLine = Contract.DispersionLineResponse
export type DispersionCalibrationVersion = Contract.DispersionCalibrationResponse
export type DispersionFrame = Contract.DispersionFrameResponse
export type DispersionOptions = Contract.CoreResponse<'GET /api/v1/dispersion/options'>

export const dispersionApi = {
  deleteDispersionTask: (token: string, taskId: number) =>
    request<void>(`/api/v1/dispersion/tasks/${taskId}`, {
      method: 'DELETE',
      headers: { Authorization: `Bearer ${token}` }
    }),
  createDispersionSession: (token: string, payload: import('./acquisition').PreliminaryCaptureCreate) => request<DispersionTask>('/api/v1/dispersion/capture-sessions', {
    method: 'POST', timeoutMs: connectionTestTimeoutMs, headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify(payload) }),
  dispersionCoordinate: (token: string, taskId: number, wavelength: number) =>
    request<Contract.DispersionCoordinateResponse>(`/api/v1/dispersion/tasks/${taskId}/coordinate?wavelength_nm=${wavelength}`, {
      headers: { Authorization: `Bearer ${token}` }
    }),
  addDispersionPoint: (token: string, taskId: number, ccd: number, point: number) =>
    request<DispersionLine>(`/api/v1/dispersion/tasks/${taskId}/line-points`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify({ ccd_index: ccd, point_index: point })
    }),
  updateDispersionWavelength: (token: string, taskId: number, lineId: number, wavelength: number, legacyInput = false) =>
    request<DispersionLine>(`/api/v1/dispersion/tasks/${taskId}/lines/${lineId}/wavelength?wavelength_nm=${wavelength}&legacy_input=${legacyInput}`, {
      method: 'PATCH', headers: { Authorization: `Bearer ${token}` }
    }),
  updateDispersionGap: (token: string, taskId: number, gap: number, gapUm: number, legacyLimits = false) =>
    request<DispersionTask>(`/api/v1/dispersion/tasks/${taskId}/gaps/${gap}?gap_um=${gapUm}&legacy_limits=${legacyLimits}`, {
      method: 'PATCH', headers: { Authorization: `Bearer ${token}` }
    }),
  saveDispersionDefaults: (token: string, payload: import('./system').PreliminaryConditions) =>
    request<Contract.DispersionDefaultsResponse>('/api/v1/dispersion/defaults', {
      method: 'PUT', headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify(payload)
    }),
  saveDispersionCurve: (token: string, id: number, name: string) =>
    request<DispersionCalibrationVersion>(`/api/v1/dispersion/calibrations/${id}/save?${new URLSearchParams({name})}`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}` }
    }),
  allDispersionPositions: (token: string, taskId: number, action: 'save' | 'restore') =>
    request<DispersionTask>(`/api/v1/dispersion/tasks/${taskId}/positions/${action}`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}` }
    }),
  manageDispersionCalibration: (token: string, id: number, action: string, name?: string) =>
    request<Contract.DispersionManagementResponse>(
      `/api/v1/dispersion/calibrations/${id}/manage?${new URLSearchParams({ action, ...(name ? { name } : {}) })}`,
      { method: 'POST', headers: { Authorization: `Bearer ${token}` } }
    ),
  setDispersionPosition: (token: string, taskId: number, lineId: number, position: number) =>
    request<DispersionLine>(`/api/v1/dispersion/tasks/${taskId}/lines/${lineId}/position?position=${position}`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` }
    }),
  dispersionOptions: (token: string) =>
    request<DispersionOptions>('/api/v1/dispersion/options', { headers: { Authorization: `Bearer ${token}` } }),
  dispersionTasks: (token: string, limit=50, offset=0) =>
    request<DispersionTask[]>(`/api/v1/dispersion/tasks?limit=${limit}&offset=${offset}`, { headers: { Authorization: `Bearer ${token}` } }),
  createDispersionTask: (token: string, payload: Record<string, unknown>) =>
    request<DispersionTask>('/api/v1/dispersion/tasks', {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    }),
  dispersionTask: (token: string, taskId: number) =>
    request<DispersionTask>(`/api/v1/dispersion/tasks/${taskId}`, { headers: { Authorization: `Bearer ${token}` } }),
  retestDispersionTask: (token: string, taskId: number) =>
    request<DispersionTask>(`/api/v1/dispersion/tasks/${taskId}/retest`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}` }
    }),
  nextDispersionBand: (token: string, taskId: number, bandName: string) =>
    request<DispersionTask>(`/api/v1/dispersion/tasks/${taskId}/next-band?${new URLSearchParams({ band_name: bandName })}`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}` }
    }),
  startDispersionTask: (token: string, taskId: number, continuous = false, bandName?: string) => {
    const query = new URLSearchParams()
    if (continuous) query.set('continuous', 'true')
    if (bandName !== undefined) query.set('band_name', bandName)
    return request<DispersionTask>(`/api/v1/dispersion/tasks/${taskId}/start${query.size ? `?${query}` : ''}`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` }
    })
  },
  stepDispersionTask: (token: string, taskId: number) =>
    request<DispersionTask>(`/api/v1/dispersion/tasks/${taskId}/step`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` }
    }),
  preheatDispersionTask: (token: string, taskId: number) =>
    request<DispersionTask>(`/api/v1/dispersion/tasks/${taskId}/preheat`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}` }
    }),
  pauseDispersionTask: (token: string, taskId: number) =>
    request<DispersionTask>(`/api/v1/dispersion/tasks/${taskId}/pause`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` }
    }),
  resumeDispersionTask: (token: string, taskId: number) =>
    request<DispersionTask>(`/api/v1/dispersion/tasks/${taskId}/resume`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` }
    }),
  stopDispersionTask: (token: string, taskId: number) =>
    request<DispersionTask>(`/api/v1/dispersion/tasks/${taskId}/stop`, {
      method: 'POST',
      timeoutMs: 70000,
      headers: { Authorization: `Bearer ${token}` }
    }),
  dispersionFrames: (token: string, taskId: number, ccdIndex?: number) =>
    request<DispersionFrame[]>(
      `/api/v1/dispersion/tasks/${taskId}/frames${ccdIndex === undefined ? '' : `?ccd_index=${ccdIndex}`}`,
      { headers: { Authorization: `Bearer ${token}` } }
    ),
  dispersionObservationSpectrum: (token: string, taskId: number, ccd: number, start: number, end: number) =>
    request<Contract.DispersionObservationResponse>(`/api/v1/dispersion/tasks/${taskId}/observation-spectrum?ccd=${ccd}&exposure_start=${start}&exposure_end=${end}`,
      { headers: { Authorization: `Bearer ${token}` } }),
  printDispersionObservation: async (token: string, taskId: number, payload: Partial<SpectrumPrintOptions> & {
    ccd: number; exposure_start: number; exposure_end: number; x_min: number; x_max: number; y_min: number; y_max: number
  }) => (await requestRaw(`/api/v1/dispersion/tasks/${taskId}/observation-spectrum/print-pdf`, {
    timeoutMs: payload.printer_name ? 300_000 : 30_000,
    method: 'POST', headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify(payload)
  })).blob(),
  addDispersionLine: (
    token: string,
    taskId: number,
    payload: { element: string; wavelength_nm: number; ccd_index: number; actual_position?: number | null }
  ) =>
    request<DispersionLine>(`/api/v1/dispersion/tasks/${taskId}/lines`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    }),
  deleteDispersionLine: (token: string, taskId: number, lineId: number) =>
    request<Contract.DispersionLineDeletion>(`/api/v1/dispersion/tasks/${taskId}/lines/${lineId}`, {
      method: 'DELETE',
      headers: { Authorization: `Bearer ${token}` }
    }),
  locateDispersionLine: (token: string, taskId: number, lineId: number) =>
    request<DispersionLine>(`/api/v1/dispersion/tasks/${taskId}/lines/${lineId}/locate`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` }
    }),
  locateAllDispersionLines: (token: string, taskId: number, legacyWindow = false) =>
    request<Contract.DispersionLocationsResponse>(
      `/api/v1/dispersion/tasks/${taskId}/lines/locate-all?legacy_window=${legacyWindow}`,
      { method: 'POST', headers: { Authorization: `Bearer ${token}` } }
    ),
  moveDispersionLine: (token: string, taskId: number, lineId: number, direction: 'short' | 'long', steps = 1) =>
    request<DispersionLine>(`/api/v1/dispersion/tasks/${taskId}/lines/${lineId}/move`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify({ direction, steps })
    }),
  saveDispersionLinePosition: (token: string, taskId: number, lineId: number) =>
    request<DispersionLine>(`/api/v1/dispersion/tasks/${taskId}/lines/${lineId}/position/save`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` }
    }),
  restoreDispersionLinePosition: (token: string, taskId: number, lineId: number) =>
    request<DispersionLine>(`/api/v1/dispersion/tasks/${taskId}/lines/${lineId}/position/restore`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` }
    }),
  fitDispersionCalibration: (
    token: string,
    taskId: number,
    payload: { name?: string; degree?: number; residual_limit_points?: number; use_legacy_limit?: boolean }
  ) =>
    request<DispersionCalibrationVersion>(`/api/v1/dispersion/tasks/${taskId}/calibrations/fit`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    }),
  publishDispersionCalibration: (token: string, calibrationVersionId: number) =>
    request<DispersionCalibrationVersion>(`/api/v1/dispersion/calibrations/${calibrationVersionId}/publish`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` }
    }),
  bindDispersionCalibration: (token: string, calibrationVersionId: number, methodId: number, methodVersion?: number) =>
    request<Contract.DispersionBindingResponse>(`/api/v1/dispersion/calibrations/${calibrationVersionId}/bind`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify({ method_id: methodId, method_version: methodVersion })
    })
}
