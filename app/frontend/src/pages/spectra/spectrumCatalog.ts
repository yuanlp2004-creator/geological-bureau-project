import type { api, SpectrumRecordSummary } from '../../api'
import type { SpectrumViewerSnapshot } from '../../stores/workbenchStore'

export type SpectrumFilters = Pick<SpectrumViewerSnapshot, 'fileGroup' | 'sourceKind' | 'search' | 'angleFilter'>
export type SpectrumTarget = { fileGroup: string; recordId?: string }
export type SpectrumScope = 'spectra' | 'evaporation'

export const groupKey = (item: SpectrumRecordSummary) =>
  item.file_group_key || (item.task_id ? `task:${item.task_id}` : `${item.kind}:${item.source_sha256}`)

const compareRecords = (a: SpectrumRecordSummary, b: SpectrumRecordSummary) =>
  (a.turn_index ?? 0) - (b.turn_index ?? 0) || (a.repeat_index ?? a.record_index) - (b.repeat_index ?? b.record_index)

type CatalogApi = Pick<typeof api, 'spectrumRecords' | 'spectrumFiles'>

export async function readSpectrumCatalog(
  service: CatalogApi, token: string, viewing: SpectrumScope, filters: SpectrumFilters,
  target: SpectrumTarget | undefined, isCurrent: () => boolean,
) {
  const { fileGroup, sourceKind, search, angleFilter } = filters
  const scope = viewing === 'evaporation' ? 'evaporation' : 'all'
  const angle = angleFilter === 'all' ? undefined : Number(angleFilter)
  const files = await service.spectrumFiles(token, scope, sourceKind, search, angle)
  if (!isCurrent()) return
  const explicit = target && fileGroup === target.fileGroup && sourceKind === 'all' && !search && angle === undefined
  let chosen = files.find(item => item.key === fileGroup) ?? (explicit ? undefined : files[0])
  let requestedId = explicit ? target.recordId : undefined

  // A task deep link may point to a source now grouped under its file key.
  if (!chosen && explicit && fileGroup.startsWith('task:')) {
    const matching = await service.spectrumRecords(token, sourceKind, angle, 0, search, scope, fileGroup)
    if (!isCurrent()) return
    const first = matching.find(item => item.id === requestedId) ?? matching.sort(compareRecords)[0]
    if (first) {
      chosen = files.find(item => item.key === groupKey(first))
      requestedId ??= first.id
    }
  }
  if (explicit && !fileGroup && requestedId) {
    for (let offset = 0; !chosen; offset += 100) {
      const page = await service.spectrumRecords(token, sourceKind, angle, offset, requestedId, scope)
      if (!isCurrent()) return
      const match = page.find(item => item.id === requestedId)
      if (match) chosen = files.find(item => item.key === groupKey(match))
      if (match || page.length < 100) break
    }
  }
  const records: SpectrumRecordSummary[] = []
  if (chosen) {
    const pageSize = chosen.key.startsWith('raw:') && chosen.record_count > 100 ? 1000 : 100
    for (let offset = 0; ; offset += pageSize) {
      const page = await service.spectrumRecords(token, sourceKind, angle, offset, search, scope, chosen.key, pageSize)
      if (!isCurrent()) return
      records.push(...page)
      if (page.length < pageSize) break
    }
  }
  const visible = viewing === 'evaporation'
    ? records.filter(item => item.format === 'edt' || item.task_kind === 'evaporation') : records
  // Session pages already follow the saved list order. The repeat index
  // starts at zero again for each sample in the queue.
  if (!chosen?.key.startsWith('session:')) visible.sort(compareRecords)
  return { files, records: visible, requestedId, angle, group: chosen?.key ?? '', missing: !!explicit && !chosen }
}
