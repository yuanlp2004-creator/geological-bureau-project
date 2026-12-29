import { request, requestRaw, type DeclaredFields } from './client'
import type * as Contract from './coreResponses.generated'

export type MethodPrintSettings = {
  elements_per_line?: number
  samples_per_page?: number
  time_mode?: 'analysis' | 'system'
  default_printer: string
  paper: string
  orientation: 'portrait' | 'landscape'
  margin_top_mm: number
  margin_right_mm: number
  margin_bottom_mm: number
  margin_left_mm: number
  layout: 'standard' | 'compact'
  font_size_pt: number
  copies: number
  duplex: 'none' | 'long_edge' | 'short_edge'
  color: boolean
  preview_before_print: boolean
}

export type PrinterOption = {
  name: string
  display_name: string
  virtual: boolean
  system: boolean
  default: boolean
}

export type PrintJob = {
  id: string
  method_id: number
  method_version: number
  printer_name: string
  status: 'rendered' | 'queued' | 'completed' | 'failed'
  pdf_path: string
  output_path: string | null
  page_count: number
  field_count: number
  error_code: string | null
  error_message: string | null
  created_at: string
}

export type MethodValidationIssue = DeclaredFields<Contract.MethodValidationIssue> & { related_field?: string }

export type AngleExposure = {
  ccd_indices?: number[]
  dispersion_calibration_id?: number | string
  line_ids?: string[]
  angle_deg: number
  storage_mode: Contract.MethodStorageMode['value']
  start_frame: number
  end_frame: number
}

export type MethodConditions = {
  ccd_layout_id: string | number
  selected_ccds: number[]
  dispersion_calibration_id: string | number
  reference_wavelength_nm: number
  actual_reference_wavelength_nm: number
  reference_width_points: number
  analysis_unit: string
  calculation_profile: 'legacy_2_0_2' | 'modern_v1'
  exposure_mode?: 'simple_mean' | 'line_interval' | null
  legacy_exposure_mode?: boolean
  pre_excitation_seconds: number
  sampling_period_seconds: number
  frame_count: number
  dark_frame_count: number
  sample_repeats: number
  standard_repeats: number
  control_repeats: number
  standard_sample_name: string
  maximum_id_deviation: number
  rsd_enabled: boolean
  rsd_threshold: number
  calibration_threshold: number
  qc_threshold: number
  abnormal_threshold: number
  angle_exposures: AngleExposure[]
  storage_profile?: string
}

// A persisted draft can contain invalid editor input. Keep the editor's field
// types separate from the version metadata and validation results on the wire.
export type MethodVersion = Omit<DeclaredFields<Contract.MethodVersion>, 'conditions' | 'lines' | 'validation_errors'> & {
  conditions: MethodConditions
  lines: SpectralLine[]
  validation_errors: MethodValidationIssue[]
}

export type StandardPoint = {
  name: string
  value: number
  active: boolean
}

export type LineDetectability = Omit<DeclaredFields<Contract.LineDetectabilityResponse>, 'angle_deg'> & {
  angle_deg?: AngleExposure['angle_deg'] | null
}

export type SpectralLineInput = {
  new_line_angle_deg?: number
  exposure_start_frame?: number | null
  exposure_end_frame?: number | null
  line_type: Contract.SpectralLineTypeOption['value']
  element: string
  wavelength_nm: number
  actual_wavelength_nm: number | null
  enabled: boolean
  critical_band: boolean
  priority: number
  background_line_id: string | null
  alignment_line_id: string | null
  internal_standard_mode: Contract.InternalStandardModeOption['value']
  internal_standard_line_id: string | null
  scan_width_points: number
  background_offset_points: number
  peak_mode: Contract.PeakModeOption['value']
  peak_width_points: number
  fit_mode: Contract.FitModeOption['value']
  coordinate_type: Contract.CoordinateTypeOption['value']
  unit: string
  value_kind: 'content' | 'concentration'
  decimal_places: number
  lower_peak: number
  minimum_peak_ratio: number
  valid_range_min: number
  valid_range_max: number
  over_limit_tolerance_percent: number
  standard_points: StandardPoint[]
}

export type SpectralLine = SpectralLineInput & DeclaredFields<Contract.MethodStoredLine> & {
  id: string
  detectability?: LineDetectability
}

export type MethodLineEdit = { line_id: string | null; input: SpectralLineInput }
export type MethodEdits = {
  expected_latest_version?: number
  conditions?: Partial<MethodConditions>
  line_edit?: MethodLineEdit
}

export type SpectralLineOptions = Contract.CoreResponse<'GET /api/v1/spectral-lines/options'>
export type MethodLineCollection = Omit<DeclaredFields<Contract.MethodLineCollectionResponse>, 'lines' | 'frame_count'> & {
  lines: SpectralLine[]
  frame_count?: MethodConditions['frame_count']
}

export type MethodRecord = Omit<DeclaredFields<Contract.MethodResponse>, 'version' | 'published_version'> & {
  version: MethodVersion | null
  published_version: MethodVersion | null
}

export type CurrentMethodState = Omit<DeclaredFields<Contract.MethodCurrentResponse>, 'method' | 'referenced_version'> & {
  method: MethodRecord | null
  referenced_version: MethodVersion | null
}

export type CcdLayoutOption = Contract.MethodLayoutOption
export type DispersionOption = Contract.MethodDispersionOption
export type MethodOptions = Contract.CoreResponse<'GET /api/v1/methods/options'>

export const methodsApi = {
  referenceOffset: (token: string, conditions: Pick<MethodConditions,
    'ccd_layout_id' | 'dispersion_calibration_id' | 'reference_wavelength_nm' | 'actual_reference_wavelength_nm'>) =>
    request<Contract.MethodOffsetResponse>('/api/v1/methods/reference-offset', {
      method: 'POST', headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify(conditions)
    }),
  methods: (token: string, includeDeleted = false) =>
    request<MethodRecord[]>(`/api/v1/methods${includeDeleted ? '?include_deleted=true' : ''}`, {
      headers: { Authorization: `Bearer ${token}` }
    }),
  exportMethodFile: async (token: string, methodId?: number) => {
    const query = methodId === undefined ? '' : `?method_id=${methodId}`
    const response = await requestRaw('/api/v1/methods/work-file/export' + query, {
      headers: { Authorization: `Bearer ${token}` }, timeoutMs: 120000
    })
    return response.blob()
  },
  methodVersions: (token: string, methodId: number) =>
    request<MethodVersion[]>(`/api/v1/methods/${methodId}/versions`, { headers: { Authorization: `Bearer ${token}` } }),
  methodOptions: (token: string) =>
    request<MethodOptions>('/api/v1/methods/options', { headers: { Authorization: `Bearer ${token}` } }),
  currentMethod: (token: string) =>
    request<CurrentMethodState>('/api/v1/methods/current', { headers: { Authorization: `Bearer ${token}` } }),
  createMethod: (token: string, payload: { name: string; description?: string; work_type?: string }) =>
    request<MethodRecord>('/api/v1/methods', {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    }),
  updateMethod: (
    token: string,
    methodId: number,
    payload: { name?: string; description?: string; work_type?: string; conditions?: Partial<MethodConditions> }
  ) =>
    request<MethodRecord>(`/api/v1/methods/${methodId}`, {
      method: 'PATCH',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    }),
  publishMethod: (token: string, methodId: number) =>
    request<MethodRecord>(`/api/v1/methods/${methodId}/publish`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` }
    }),
  saveMethod: (
    token: string,
    methodId: number,
    payload: MethodEdits & { name?: string; description?: string; work_type?: string }
  ) => request<MethodRecord>(`/api/v1/methods/${methodId}/save`, {
    method: 'POST', headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify(payload)
  }),
  copyMethod: (token: string, methodId: number, name: string, edits: MethodEdits = {}) =>
    request<MethodRecord>(`/api/v1/methods/${methodId}/copy`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify({ name, ...edits })
    }),
  openMethod: (token: string, methodId: number, resumePaused = false) =>
    request<MethodRecord>(`/api/v1/methods/${methodId}/open${resumePaused ? '?resume_paused=true' : ''}`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` }
    }),
  pauseMethod: (token: string, methodId: number) =>
    request<MethodRecord>(`/api/v1/methods/${methodId}/pause`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` }
    }),
  resumeMethod: (token: string, methodId: number) =>
    request<MethodRecord>(`/api/v1/methods/${methodId}/resume`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` }
    }),
  deleteMethod: (token: string, methodId: number) =>
    request<Contract.MethodDeletionResponse>(`/api/v1/methods/${methodId}`, {
      method: 'DELETE',
      headers: { Authorization: `Bearer ${token}` }
    }),
  spectralLineOptions: (token: string) =>
    request<SpectralLineOptions>('/api/v1/spectral-lines/options', { headers: { Authorization: `Bearer ${token}` } }),
  methodLines: (token: string, methodId: number, version?: number) =>
    request<MethodLineCollection>(`/api/v1/methods/${methodId}/lines${version === undefined ? '' : `?version=${version}`}`, {
      headers: { Authorization: `Bearer ${token}` }
    }),
  detectLine: (
    token: string,
    methodId: number,
    payload: { line_id?: string; new_line_angle_deg?: number; wavelength_nm: number; actual_wavelength_nm?: number | null; scan_width_points?: number }
  ) =>
    request<LineDetectability>(`/api/v1/methods/${methodId}/lines/detect`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    }),
  createLine: (token: string, methodId: number, payload: SpectralLineInput) =>
    request<MethodRecord>(`/api/v1/methods/${methodId}/lines`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    }),
  updateLine: (token: string, methodId: number, lineId: string, payload: SpectralLineInput) =>
    request<MethodRecord>(`/api/v1/methods/${methodId}/lines/${lineId}`, {
      method: 'PATCH',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    }),
  deleteLine: (token: string, methodId: number, lineId: string) =>
    request<MethodRecord>(`/api/v1/methods/${methodId}/lines/${lineId}`, {
      method: 'DELETE',
      headers: { Authorization: `Bearer ${token}` }
    }),
  reorderLines: (token: string, methodId: number, lineIds: string[]) =>
    request<MethodRecord>(`/api/v1/methods/${methodId}/lines/reorder`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify({ line_ids: lineIds })
    }),
  methodPrintSettings: (token: string) =>
    request<MethodPrintSettings>('/api/v1/method-print/settings', { headers: { Authorization: `Bearer ${token}` } }),
  saveMethodPrintSettings: (token: string, settings: MethodPrintSettings) =>
    request<MethodPrintSettings>('/api/v1/method-print/settings', {
      method: 'PATCH',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(settings)
    }),
  methodPrinters: (token: string) =>
    request<{ printers: PrinterOption[] }>('/api/v1/method-print/printers', {
      headers: { Authorization: `Bearer ${token}` }
    }),
  printerPapers: (token: string, printerName: string) =>
    request<{ papers: { code: string; display_name: string; width_mm: number; height_mm: number }[] }>(
      `/api/v1/method-print/papers?printer_name=${encodeURIComponent(printerName)}`,
      { headers: { Authorization: `Bearer ${token}` } }
    ),
  checkPrinterConnection: (token: string, settings: MethodPrintSettings) =>
    request<{ connected: boolean; printer_name: string; driver: string; submitted: boolean }>(
      '/api/v1/method-print/check-connection',
      { method: 'POST', headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify(settings) }
    ),
  methodPreview: async (token: string, methodId: number, version: number | null, settings: MethodPrintSettings) => {
    const response = await requestRaw(`/api/v1/methods/${methodId}/preview`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify({ version, settings })
    })
    return {
      html: await response.text(),
      pageCount: Number(response.headers.get('X-Page-Count') ?? 0),
      fieldCount: Number(response.headers.get('X-Field-Count') ?? 0),
      version: Number(response.headers.get('X-Method-Version') ?? version ?? 0)
    }
  },
  methodPdf: async (token: string, methodId: number, version: number | null, settings: MethodPrintSettings) => {
    const response = await requestRaw(`/api/v1/methods/${methodId}/pdf`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify({ version, settings })
    })
    return {
      blob: await response.blob(),
      pageCount: Number(response.headers.get('X-Page-Count') ?? 0),
      fieldCount: Number(response.headers.get('X-Field-Count') ?? 0)
    }
  },
  methodText: async (token: string, methodId: number, version: number | null) => {
    const response = await requestRaw(`/api/v1/methods/${methodId}/text`, {
      method:'POST',headers:{Authorization:`Bearer ${token}`},body:JSON.stringify({version})
    })
    return response.blob()
  },
  printMethod: (
    token: string,
    methodId: number,
    version: number | null,
    settings: MethodPrintSettings,
    printerName: string
  ) =>
    request<PrintJob>(`/api/v1/methods/${methodId}/print`, {
      timeoutMs: 300000,
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify({ version, settings, printer_name: printerName })
    }),
  methodPrintJobs: (token: string, methodId: number) =>
    request<{ jobs: PrintJob[] }>(`/api/v1/methods/${methodId}/print-jobs`, {
      headers: { Authorization: `Bearer ${token}` }
    })
}
