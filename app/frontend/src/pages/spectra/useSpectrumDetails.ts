import { useEffectEvent, useLayoutEffect, useMemo, useState } from 'react'
import { api, type SpectrumRecord } from '../../api'
import { displaySampleNumber, type useSpectrumCatalog } from './useSpectrumCatalog'
import { useSpectrumRequest } from './useSpectrumRequest'

type Details = Record<string, SpectrumRecord>
type DetailSource = Pick<ReturnType<typeof useSpectrumCatalog>,
  'query' | 'ready' | 'selection' | 'selected' | 'summaries' | 'sampleNumbers' | 'restoration'>
type Result = { query: string; isCurrent: () => boolean } & (
  | { status: 'ready'; data: Details }
  | { status: 'failed'; message: string }
)
const empty: Details = {}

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
  const query = JSON.stringify([catalog.query, ready, displayIds, ccd, line, raw, exposureEnabled,
    exposureStart, exposureEnd, methodVersionId, referencePointDelta, revision])
  const { begin, invalidate } = useSpectrumRequest(query, restoration.isSessionCurrent)
  const notify = useEffectEvent(onToast)

  useLayoutEffect(() => {
    if (!ready || !displayIds.length) {
      setResult(null)
      return
    }
    const isCurrent = begin()
    if (!isCurrent()) return
    const requests = displayIds.map(async id => {
      const summary = summaries.find(item => item.id === id)
      const nextCcd = Math.max(0, Math.min((summary?.ccd_count ?? 1) - 1, ccd))
      const useFrames = exposureEnabled && summary?.turn_bands?.[nextCcd]?.storage_mode !== 'averaged'
      const record = await api.spectrum(token, id, {
        ccd: nextCcd, line, detail: 'summary', methodVersionId, referenceOffsetPoints: referencePointDelta,
        intensityMode: summary?.kind === 'raw' ? 'legacy_2_0_2' : 'stored',
        exposureStart: useFrames ? exposureStart : undefined,
        exposureEnd: useFrames ? exposureEnd : undefined,
      })
      if (record.id !== id) throw new Error('返回的谱图记录与选择不一致')
      return [id, record] as const
    })
    void Promise.all(requests).then(loaded => {
      if (!isCurrent()) return
      const coordinates = new Set(loaded.map(([, item]) =>
        item.coordinate_system ?? (item.kind === 'raw' ? 'legacy_wavelength' : 'result_index')))
      if (coordinates.size > 1) throw new Error('叠加来源的坐标和单位不可比，请取消叠加后分别查看')
      setResult({ query, isCurrent, status: 'ready', data: Object.fromEntries(loaded) })
    }).catch(error => {
      if (!isCurrent()) return
      const message = error instanceof Error ? error.message : '无法读取谱图数据'
      setResult({ query, isCurrent, status: 'failed', message })
      notify(message)
    })
  }, [begin, query, ready, displayIds, summaries, token, ccd, line, methodVersionId, referencePointDelta,
    exposureEnabled, exposureStart, exposureEnd])

  // A → B → A must not display or persist A's previous response while the new one is loading.
  const settled = result?.query === query && result.isCurrent() ? result : null
  const details = settled?.status === 'ready' ? settled.data : empty
  const loaded = selectedId ? details[selectedId] : null
  const active = useMemo(() => loaded && (loaded.kind === 'result' || loaded.ccd?.position === ccd)
    ? displaySampleNumber(loaded, sampleNumbers) : null, [loaded, ccd, sampleNumbers])
  const reload = () => {
    invalidate()
    setRevision(value => value + 1)
  }
  return {
    query, ready: settled?.status === 'ready', busy: ready && !!displayIds.length && !settled,
    error: settled?.status === 'failed' ? settled.message : '', reload, active, details, displayIds,
    selectedBand, raw, storageMode, exposureEnabled,
  }
}
