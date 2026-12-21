import { request, requestRaw, type DeclaredFields } from './client'
import type * as Contract from './coreResponses.generated'
import type { AnalysisSampleNumber } from './analysis'

export type SpectrumPrintOptions = {
  print_scope: 'visible' | 'ccd'
  print_layers: Array<'curve' | 'grayscale'>
  print_scale: 'fit_long' | 'fit_short' | 'ccd_10x'
  paper: 'A4' | 'A3' | 'Letter'
  printer_name?: string
}

export type SpectrumRecordSummary = Contract.SpectrumRecordSummary
export type SpectrumFileSummary = Contract.SpectrumFileSummary
export type SpectrumSampleNumbers = Contract.SpectrumSampleNumbersResponse
export type SpectrumPoint = Contract.SpectrumPoint
export type SpectrumRecord = Contract.CoreResponse<'GET /api/v1/spectra/{record_id}'>
export type SpectrumPointDetails = DeclaredFields<Contract.SpectrumPointDetails>
export type SpectrumPointFrames = DeclaredFields<Contract.SpectrumPointFrames>
export type SpectrumCalibrationPosition = Contract.SpectrumWorkbenchPosition
export type SpectrumConcentrationPreview = DeclaredFields<Contract.SpectrumConcentrationPreview>
export type PointDetailsAnalysis = { runId: number; samplePosition: number; bandPosition?: number }

export const spectrumPointDetailsPath = (recordId: string, analysis?: PointDetailsAnalysis) =>
  analysis ? `/api/v1/analyses/runs/${analysis.runId}/spectra/${analysis.samplePosition}/point-details`
    : recordId.startsWith('dispersion:') ? `/api/v1/dispersion/tasks/${encodeURIComponent(recordId.slice('dispersion:'.length))}/point-details`
    : `/api/v1/spectra/${encodeURIComponent(recordId)}/point-details`

const spectrumPointQuery = (ccd: number, point: number, analysis?: PointDetailsAnalysis, offset?: number) =>
  `ccd=${ccd}&point=${point}${offset == null ? '' : `&reference_offset_points=${offset}`}${analysis?.bandPosition == null ? '' : `&band_position=${analysis.bandPosition}`}`

function unpackColumns(record: SpectrumRecord): SpectrumRecord {
  const columns = record.ccd_columns
  if (!columns) return record
  const { index, position, steps, wavelengths_nm, values } = columns
  if (steps.length !== values.length || wavelengths_nm.length !== values.length)
    throw new Error('谱图坐标与强度点数不一致')
  const points = values.map((value, point_index) => ({
    point_index, step: steps[point_index], wavelength_nm: wavelengths_nm[point_index], value,
  }))
  const { ccd_columns: _, ...rest } = record
  return { ...rest, ccd: { index, position, points } } as SpectrumRecord
}

export const spectrumViewerApi = {
  spectrumSampleNumbers: (token: string, group: string, signal?: AbortSignal) =>
    request<SpectrumSampleNumbers>(`/api/v1/spectra/sample-numbers?group=${encodeURIComponent(group)}`, {
      headers: { Authorization: `Bearer ${token}` }, signal,
    }),
  saveSpectrumSampleNumbers: (token: string, group: string, revision: string, entries: AnalysisSampleNumber[], preserveRemaining = false) =>
    request<SpectrumSampleNumbers>(`/api/v1/spectra/sample-numbers?group=${encodeURIComponent(group)}`, {
      method: 'PUT', headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify({ revision, entries, preserve_remaining: preserveRemaining }),
    }),
  spectrumConcentrations: (token: string, recordId: string, signal: AbortSignal) =>
    request<SpectrumConcentrationPreview>(`/api/v1/spectra/${encodeURIComponent(recordId)}/concentrations`, {
      headers: { Authorization: `Bearer ${token}` }, signal,
    }),
  calibrateSpectrum: (token: string, recordId: string, ccd: number, scope: 'reference' | 'all',
    interval: [number, number] | undefined, priorPositions: Record<string, number>, methodVersionId?: number) =>
    request<Contract.SpectrumWorkbenchCalibrationResponse>(`/api/v1/spectra/${encodeURIComponent(recordId)}/calibration`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify({ ccd, scope, exposure_start: interval?.[0], exposure_end: interval?.[1],
        prior_positions: priorPositions, method_version_id: methodVersionId }),
    }),
  spectrumDisplayProfiles: (token: string) => request<Contract.SpectrumDisplayProfile[]>('/api/v1/spectra/display-profiles', {headers:{Authorization:`Bearer ${token}`}}),
  copySpectrumPointDetails: (token: string, recordId: string, ccd: number, point: number, vertical: boolean,
    analysis?: PointDetailsAnalysis, offset?: number) =>
    request<Contract.SpectrumPointCopy>(`${spectrumPointDetailsPath(recordId, analysis)}/copy?${spectrumPointQuery(ccd, point, analysis, offset)}&orientation=${vertical ? 'vertical' : 'horizontal'}`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}` }
    }),
  spectrumPointDetails: (token: string, recordId: string, ccd: number, point: number,
    analysis?: PointDetailsAnalysis, offset?: number) =>
    request<SpectrumPointDetails>(`${spectrumPointDetailsPath(recordId, analysis)}?${spectrumPointQuery(ccd, point, analysis, offset)}`, {
      headers: { Authorization: `Bearer ${token}` }
    }),
  spectrumPointFrames: (token: string, recordId: string, ccd: number, analysis?: PointDetailsAnalysis, signal?: AbortSignal, offset?: number) =>
    request<SpectrumPointFrames>(`${spectrumPointDetailsPath(recordId, analysis)}?${spectrumPointQuery(ccd, 0, analysis, offset)}&all_points=true`, {
      headers: { Authorization: `Bearer ${token}` }, signal
    }),
  printSpectrumPointDetails: async (token: string, recordId: string, ccd: number, point: number,
    analysis?: PointDetailsAnalysis, offset?: number) =>
    (await requestRaw(`${spectrumPointDetailsPath(recordId, analysis)}/print?${spectrumPointQuery(ccd, point, analysis, offset)}`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}` }
    })).blob(),
  spectrumFiles: (token:string, scope='all',kind='all',search='',angleDeg?:number) => {
    const query=new URLSearchParams({scope,kind,query:search})
    if(angleDeg!==undefined)query.set('angle_deg',String(angleDeg))
    return request<SpectrumFileSummary[]>(`/api/v1/spectra/files?${query}`,{headers:{Authorization:`Bearer ${token}`}})
  },
  spectrumRecords: (token: string, kind = 'all', angleDeg?: number, offset = 0, search = '', scope = 'all', group = '', limit = 100) => {
    const query = new URLSearchParams({ kind, offset: String(offset), query: search })
    if (limit !== 100) query.set('limit', String(limit))
    if(scope!=='all')query.set('scope',scope)
    if(group)query.set('group',group)
    if (angleDeg !== undefined) query.set('angle_deg', String(angleDeg))
    return request<SpectrumRecordSummary[]>(`/api/v1/spectra/records?${query}`, {
      headers: { Authorization: `Bearer ${token}` }
    })
  },
  spectrum: (
    token: string,
    recordId: string,
    params: {
      ccd?: number
      line?: number
      detail?: 'summary' | 'frame'
      metadataOnly?: boolean
      phase?: 'burn' | 'dark'
      frame?: number
      methodVersionId?: number
      referenceOffsetPoints?: number
      intensityMode?: "stored"|"legacy_2_0_2"
      exposureStart?: number
      exposureEnd?: number
    } = {}
  ) => {
    const query = new URLSearchParams()
    if (params.ccd !== undefined) query.set('ccd', String(params.ccd))
    if (params.line !== undefined) query.set('line', String(params.line))
    if (recordId.startsWith('raw:') && params.detail === 'summary' && !params.metadataOnly)
      query.set('point_columns', 'true')
    if (params.metadataOnly) query.set('metadata_only', 'true')
    if (params.detail) query.set('detail', params.detail)
    if (params.phase) query.set('phase', params.phase)
    if (params.frame !== undefined) query.set('frame', String(params.frame))
    if (params.methodVersionId) query.set('method_version_id', String(params.methodVersionId))
    if (params.referenceOffsetPoints) query.set('reference_offset_points', String(params.referenceOffsetPoints))
    if(params.intensityMode)query.set('intensity_mode',params.intensityMode)
    if (params.exposureStart !== undefined) query.set('exposure_start', String(params.exposureStart))
    if (params.exposureEnd !== undefined) query.set('exposure_end', String(params.exposureEnd))
    return request<SpectrumRecord>(`/api/v1/spectra/${encodeURIComponent(recordId)}${query.size ? `?${query}` : ''}`, {
      headers: { Authorization: `Bearer ${token}` }
    }).then(unpackColumns)
  },
  spectrumOverlay: async (token: string, ids: string[], params: {
    ccd: number; line: number; methodVersionId?: number; exposureStart?: number; exposureEnd?: number
  }) => {
    const query = new URLSearchParams({ ccd: String(params.ccd), line: String(params.line) })
    ids.forEach(id => query.append('record_ids', id))
    if (params.methodVersionId) query.set('method_version_id', String(params.methodVersionId))
    if (params.exposureStart !== undefined) query.set('exposure_start', String(params.exposureStart))
    if (params.exposureEnd !== undefined) query.set('exposure_end', String(params.exposureEnd))
    const records = await request<SpectrumRecord[]>(`/api/v1/spectra/overlay?${query}`, {
      headers: { Authorization: `Bearer ${token}` }
    })
    return records.map(unpackColumns)
  },
  exportSpectrum: async (
    token: string,
    recordId: string,
    params: {
      ccd: number
      line: number
      detail?: 'summary' | 'frame'
      phase?: 'burn' | 'dark'
      frame?: number
      referenceOffsetPoints?: number
      intensityMode?: "stored"|"legacy_2_0_2"
      exposureStart?: number
      exposureEnd?: number
      xMin: number
      xMax: number
      referenceShift: number
    }
  ) => {
    const query = new URLSearchParams({
      ccd: String(params.ccd),
      line: String(params.line),
      x_min: String(params.xMin),
      x_max: String(params.xMax),
      reference_shift: String(params.referenceShift)
    })
    if (params.detail) query.set('detail', params.detail)
    if (params.phase) query.set('phase', params.phase)
    if (params.frame !== undefined) query.set('frame', String(params.frame))
    if (params.referenceOffsetPoints) query.set('reference_offset_points', String(params.referenceOffsetPoints))
    if(params.intensityMode)query.set('intensity_mode',params.intensityMode)
    if (params.exposureStart !== undefined) query.set('exposure_start', String(params.exposureStart))
    if (params.exposureEnd !== undefined) query.set('exposure_end', String(params.exposureEnd))
    const response = await requestRaw(`/api/v1/spectra/${encodeURIComponent(recordId)}/export?${query}`, {
      headers: { Authorization: `Bearer ${token}` }
    })
    return {
      blob: await response.blob(),
      filename: response.headers.get('Content-Disposition') ?? `spectrum-${recordId}.csv`
    }
  },
  auditSpectrumPrint: (
    token: string,
    recordId: string,
    payload: {
      visible_x_min: number
      visible_x_max: number
      visible_y_min: number
      visible_y_max: number
      ccd: number
      line: number
      mode: 'mean' | 'peak' | 'back' | 'value' | 'frame'
      reference_shift: number
      selected_record_ids: string[]
    }
  ) =>
    request<Contract.SpectrumPrintResponse>(`/api/v1/spectra/${encodeURIComponent(recordId)}/print`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    }),
  printSpectrumPdf: async (
    token: string,
    recordId: string,
    payload: Partial<SpectrumPrintOptions> & {
      reference_offset_points?: number
      capture_turn_index?: number
      visible_x_axis?: 'native' | 'point_index'
      intensity_mode?: 'stored'|'legacy_2_0_2'
      visible_x_min: number
      visible_x_max: number
      visible_y_min: number
      visible_y_max: number
      ccd: number
      line: number
      mode: 'mean' | 'peak' | 'back' | 'value' | 'frame'
      reference_shift: number
      selected_record_ids: string[]
      priority_record_id?: string
      frame_phase: 'burn' | 'dark'
      frame_index: number
      exposure_start?: number
      exposure_end?: number
    }
  ) => {
    const response = await requestRaw(`/api/v1/spectra/${encodeURIComponent(recordId)}/print-pdf`, {
      method: 'POST',
      timeoutMs: payload.printer_name ? 300_000 : 30_000,
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    })
    return {
      blob: await response.blob(),
      filename: response.headers.get('Content-Disposition') ?? `spectrum-${recordId.replace(':', '-')}.pdf`,
      curveCount: Number(response.headers.get('X-Curve-Count') ?? 0),
      pointCount: Number(response.headers.get('X-Visible-Point-Count') ?? 0)
    }
  }
}
