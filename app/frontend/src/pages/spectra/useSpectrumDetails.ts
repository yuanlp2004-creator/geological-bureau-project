import { useEffectEvent, useLayoutEffect, useMemo, useState } from 'react'
import { api, type SpectrumRecord } from '../../api'
import { stepToWavelength } from '../../components/wavelength'
import { displaySampleNumber, type useSpectrumCatalog } from './useSpectrumCatalog'
import { useSpectrumRequest } from './useSpectrumRequest'

type Details = Record<string, SpectrumRecord>
type DetailSource = Pick<ReturnType<typeof useSpectrumCatalog>,
  'query' | 'ready' | 'busy' | 'filePicker' | 'selection' | 'selected' | 'summaries' | 'sampleNumbers' | 'restoration'>
type Result = { query: string; isCurrent: () => boolean } & (
  | { status: 'ready'; data: Details; scope: string }
  | { status: 'failed'; message: string }
)
const empty: Details = {}

function comparable(records: SpectrumRecord[]) {
  return new Set(records.map(item =>
    item.coordinate_system ?? (item.kind === 'raw' ? 'legacy_wavelength' : 'result_index'))).size <= 1
}

// A manual reference move changes the wavelength assigned to a detector step,
// never the intensities. Always project from the unmodified server response.
function projectReference(record: SpectrumRecord, delta: number): SpectrumRecord {
  if (!record.ccd || record.kind !== 'raw' || record.method_compatible === false) return record
  const coefficients = record.layout?.ws_cof as number[] | undefined
  const offset = (record.reference_offset_points ?? 0) + delta
  const points = record.ccd.points.map(point => ({
    ...point,
    wavelength_nm: point.step == null || !coefficients ? null : stepToWavelength(point.step + offset, coefficients),
  }))
  return { ...record, reference_offset_points: offset, ccd: { ...record.ccd, points } }
}

export function useSpectrumDetails(
  token: string, catalog: DetailSource, methodVersionId: number | undefined,
  referencePointDelta: number, onToast: (message: string) => void,
) {
  const { selection, selected, sampleNumbers, summaries, ready, restoration } = catalog
  const { selectedId, overlayIds, ccd, line, exposureStart, exposureEnd } = selection
  const raw = selected != null && selected.kind !== 'result'
  const selectedBand = selected?.turn_bands?.[ccd]
  const storageMode = selectedBand?.storage_mode ?? selected?.storage_mode
  const exposureEnabled = raw && (selectedBand ? storageMode === 'full_interval' : Boolean(selected?.available?.burn))
  const displayIds = useMemo(() => {
    if (!selectedId) return []
    if (!raw) return [selectedId]
    return Array.from(new Set([selectedId, ...overlayIds])).slice(0, 8)
  }, [selectedId, overlayIds, raw])

  const [revision, setRevision] = useState(0)
  const [result, setResult] = useState<Result | null>(null)
  // Only immutable, imported detector data is reusable. Never carry readings
  // across a file change, refresh, method change, retry or sign-in boundary.
  const cache = useMemo(() => new Map<string, SpectrumRecord>(),
    [catalog.query, token, methodVersionId, revision])
  const scope = JSON.stringify([token, catalog.filePicker.currentGroup, methodVersionId])
  const query = JSON.stringify([catalog.query, ready, displayIds, ccd, line, raw, exposureEnabled,
    exposureStart, exposureEnd, methodVersionId, revision])
  const { begin, invalidate } = useSpectrumRequest(query, restoration.isSessionCurrent)
  const notify = useEffectEvent(onToast)

  const requestSet = useMemo(() => {
    const requests = displayIds.map(id => {
      const summary = summaries.find(item => item.id === id)
      const nextCcd = Math.max(0, Math.min((summary?.ccd_count ?? 1) - 1, ccd))
      const storage = summary?.turn_bands?.[nextCcd]?.storage_mode ?? summary?.storage_mode
      const useFrames = exposureEnabled && storage !== 'averaged'
      const options = {
        ccd: nextCcd, line, detail: 'summary' as const, methodVersionId,
        intensityMode: summary?.kind === 'raw' || useFrames ? 'legacy_2_0_2' as const : 'stored' as const,
        exposureStart: useFrames ? exposureStart : undefined,
        exposureEnd: useFrames ? exposureEnd : undefined,
      }
      const key = JSON.stringify([id, options])
      return { id, key, options, hit: cache.get(key) }
    })

    const hits = requests.flatMap(item => item.hit ? [item.hit] : [])
    const cached = hits.length && hits.length === requests.length && comparable(hits)
      ? Object.fromEntries(hits.map(item => [item.id, item])) : null
    return { requests, cached }
  }, [displayIds, summaries, ccd, line, methodVersionId, cache, exposureEnabled, exposureStart, exposureEnd])

  useLayoutEffect(() => {
    if (!ready && catalog.busy) return
    if (!ready || !displayIds.length) {
      setResult(null)
      return
    }
    const { requests, cached } = requestSet
    if (cached) {
      // Going back to a cached record can recover from a failed request.
      // Remember that a valid frame is visible for the next cold selection.
      const isCurrent = begin()
      setResult(previous => previous?.status === 'ready' && previous.scope === scope
        ? previous : { query, isCurrent, status: 'ready', scope, data: cached })
      return
    }
    const isCurrent = begin()
    if (!isCurrent()) return
    const accept = (records: SpectrumRecord[]) => {
      if (!isCurrent()) return
      if (!comparable(records)) throw new Error('叠加来源的坐标和单位不可比，请取消叠加后分别查看')
      records.forEach((record, i) => {
        if (record.kind !== 'raw' || !record.id.startsWith('raw:') || record.method_compatible === false) return
        const { key } = requests[i]
        cache.delete(key)
        cache.set(key, record)
        if (cache.size > 24) cache.delete(cache.keys().next().value!)
      })
      setResult({ query, isCurrent, status: 'ready', scope, data: Object.fromEntries(records.map(item => [item.id, item])) })
    }
    const fail = (error: unknown) => {
      if (!isCurrent()) return
      const message = error instanceof Error ? error.message : '无法读取谱图数据'
      setResult({ query, isCurrent, status: 'failed', message })
      notify(message)
    }
    const misses = requests.filter(item => !item.hit)
    const shared = misses.length > 1 && misses.every(({ id, options }) =>
      id.startsWith('raw:') && options.intensityMode === 'legacy_2_0_2'
      && JSON.stringify(options) === JSON.stringify(misses[0].options))
    const overlay = shared ? api.spectrumOverlay(token, misses.map(item => item.id), misses[0].options) : null
    void Promise.all(requests.map(async request => {
      const { id, options, hit } = request
      const record = hit ?? (overlay ? (await overlay)[misses.indexOf(request)] : await api.spectrum(token, id, options))
      if (!record || record.id !== id || (record.kind !== 'result' && record.ccd?.position !== options.ccd))
        throw new Error('返回的谱图记录或 CCD 与选择不一致')
      return record
    })).then(accept).catch(fail)
  }, [begin, query, ready, displayIds, token, cache, scope, catalog.busy, requestSet])

  // Cache hits resolve in the selection render. Only completed, validated
  // responses from this session can drive tools, persistence and export.
  const settled = ready && requestSet.cached && restoration.isSessionCurrent()
    ? { status: 'ready' as const, data: requestSet.cached }
    : result?.query === query && result.isCurrent() ? result : null
  const source = settled?.status === 'ready' ? settled.data : empty
  const details = useMemo(() => referencePointDelta
    ? Object.fromEntries(Object.entries(source).map(([id, record]) => [id, projectReference(record, referencePointDelta)]))
    : source, [source, referencePointDelta])
  const loaded = selectedId ? details[selectedId] : null
  const active = useMemo(() => loaded && (loaded.kind === 'result' || loaded.ccd?.position === ccd)
    ? displaySampleNumber(loaded, sampleNumbers) : null, [loaded, ccd, sampleNumbers])
  const reload = () => {
    invalidate()
    setRevision(value => value + 1)
  }
  const switching = (ready || catalog.busy) && !!displayIds.length && !settled &&
    result?.status === 'ready' && result.scope === scope && restoration.isSessionCurrent()
  return {
    query, ready: settled?.status === 'ready', busy: ready && !!displayIds.length && !settled,
    switching,
    error: settled?.status === 'failed' ? settled.message : '', reload, active, details, displayIds,
    selectedBand, raw, storageMode, exposureEnabled,
  }
}
