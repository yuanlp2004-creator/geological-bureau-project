import { useCallback, useEffectEvent, useLayoutEffect, useMemo, useReducer, useRef, useState } from 'react'
import { api } from '../../api'
import type { SpectrumSampleNumbers } from '../../api/spectrumViewer'
import type { SpectrumViewerSnapshot } from '../../stores/workbenchStore'
import { readSpectrumCatalog, type SpectrumFilters, type SpectrumScope, type SpectrumTarget } from './spectrumCatalog'
import { initialSelection, spectrumSelection } from './spectrumSelection'
import { useSpectrumRequest, type SettledSpectrumRequest } from './useSpectrumRequest'
import { useSpectrumRestoration } from './useSpectrumRestoration'

type Options = {
  token: string; viewing: SpectrumScope; onToast: (message: string) => void
  scopeKey: string | null; userId?: number; initialFileGroup: string; initialRecordId?: string
}

type Catalog = NonNullable<Awaited<ReturnType<typeof readSpectrumCatalog>>>
type SampleNumberMap = Record<string, SpectrumSampleNumbers['records'][number]>

export function displaySampleNumber<T extends { id: string; sample_name?: string | null }>(record: T, numbers: SampleNumberMap): T {
  const label = numbers[record.id]
  return label ? { ...record, sample_name: label.sample_name, sample_no: label.sample_no } : record
}

export function useSpectrumCatalog({ token, viewing, onToast, scopeKey, userId, initialFileGroup, initialRecordId }: Options) {
  const hasExplicitTarget = Boolean(initialFileGroup || initialRecordId)
  const [filters, setFilters] = useState<SpectrumFilters>({
    fileGroup: initialFileGroup, sourceKind: 'all', search: '', angleFilter: 'all',
  })
  const [target, setTarget] = useState<SpectrumTarget | undefined>(
    hasExplicitTarget ? { fileGroup: initialFileGroup, recordId: initialRecordId } : undefined)
  const [revision, setRevision] = useState(0)
  const [result, setResult] = useState<(SettledSpectrumRequest & Catalog) | null>(null)
  const [busy, setBusy] = useState(false)
  const [fileNames, setFileNames] = useState<Record<string, string>>({})
  const [sampleNumbers, setSampleNumbers] = useState<SampleNumberMap>({})
  const reopening = useRef<string | null>(null)
  const [selection, dispatch] = useReducer(spectrumSelection, initialSelection)

  const restoreFilters = useCallback(({ fileGroup, sourceKind, search, angleFilter }: SpectrumViewerSnapshot) => {
    setFilters({ fileGroup, sourceKind, search, angleFilter })
  }, [])
  const restoration = useSpectrumRestoration(scopeKey, userId, hasExplicitTarget, restoreFilters)
  const { queryReady, isSessionCurrent, cancelRestore, matchList } = restoration
  const query = JSON.stringify([token, viewing, filters, revision, target])
  const { begin, invalidate } = useSpectrumRequest(query, isSessionCurrent)
  const notify = useEffectEvent(onToast)

  useLayoutEffect(() => {
    if (!queryReady) return
    const isCurrent = begin()
    if (!isCurrent()) return
    setBusy(true)
    void readSpectrumCatalog(api, token, viewing, filters, target, isCurrent).then(catalog => {
      if (!catalog || !isCurrent()) return
      const { records, angle, requestedId } = catalog
      const restoring = matchList(records, records[0])
      if (restoring?.missing) notify(restoring.record
        ? '原选中谱图记录已不存在，已切换至首条记录'
        : '原选中谱图记录已不存在，当前没有可查看的记录')
      setResult(previous => {
        const unchanged = previous?.group === catalog.group
          && JSON.stringify(previous.records) === JSON.stringify(records)
        return { ...catalog, records: unchanged ? previous.records : records, query, isCurrent }
      })
      setSampleNumbers(current => Object.keys(current).length ? {} : current)
      if (reopening.current === catalog.group) dispatch({ type: 'open' })
      reopening.current = null
      dispatch({ type: 'catalog', records, angle, requestedId, restore: restoring?.snapshot })
    }).catch(error => {
      if (isCurrent()) notify(error instanceof Error ? error.message : '无法读取谱图记录')
    }).finally(() => {
      if (isCurrent()) setBusy(false)
    })
  }, [queryReady, begin, token, viewing, filters, query, target, matchList])

  const ready = result?.query === query && result.isCurrent()
  const records = useMemo(() => (result?.records ?? []).map(record => displaySampleNumber(record, sampleNumbers)),
    [result?.records, sampleNumbers])
  const selected = result?.records.find(item => item.id === selection.selectedId) ?? null

  const changeFilters = (changes: Partial<SpectrumFilters>) => {
    cancelRestore()
    reopening.current = null
    setFilters(current => ({ ...current, ...changes }))
  }
  const refresh = () => {
    invalidate()
    setBusy(true)
    setRevision(value => value + 1)
  }
  const openFile = (fileGroup: string, opened?: { sha: string; path: string }, recordId?: string) => {
    setTarget(recordId ? { fileGroup, recordId } : undefined)
    if (opened) setFileNames(current => ({ ...current, [opened.sha]: opened.path.split(/[\\/]/).pop() || opened.path }))
    changeFilters({ fileGroup, ...(opened && { sourceKind: 'raw', search: opened.sha, angleFilter: 'all' }),
      ...(recordId && { sourceKind: 'all', search: '', angleFilter: 'all' }) })
    refresh()
    if (result?.group === fileGroup) {
      // Keep the last confirmed plot while the same file is rechecked.
      // Reset selection in the same render as the new catalog.
      reopening.current = fileGroup
    } else {
      setResult(null)
      dispatch({ type: 'open' })
    }
  }
  const applyNumbers = (snapshot: SpectrumSampleNumbers) => {
    if (!ready || !result.isCurrent()) return
    setSampleNumbers(current => ({ ...current, ...Object.fromEntries(snapshot.records.map(item => [item.record_id, item])) }))
    dispatch({ type: 'lock', locked: false })
    onToast('样品编号已保存')
  }
  const filePicker = {
    filters, files: result?.files ?? [], fileNames, changeFilters,
    missing: result?.missing ?? !!target, currentGroup: result?.group ?? '',
  }
  return {
    restoration, hasExplicitTarget, filePicker, selection, dispatch, revision, query, ready, busy,
    records, summaries: result?.records ?? records, selected, sampleNumbers, applyNumbers, openFile, refresh,
  }
}
