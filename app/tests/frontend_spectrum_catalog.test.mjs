import assert from 'node:assert/strict'
import test from 'node:test'
import { readSpectrumCatalog } from '../frontend/src/pages/spectra/spectrumCatalog.ts'
import { initialSelection, spectrumSelection } from '../frontend/src/pages/spectra/spectrumSelection.ts'

const filters = { fileGroup: '', sourceKind: 'all', search: '', angleFilter: 'all' }
const row = (index, group = 'raw:test') => ({
  kind: 'raw', format: 'cdt', id: `raw:${index}`, file_group_key: group, record_index: index,
  ccd_count: 2, burn_count: 12,
})
const read = (service, target, current = () => true) =>
  readSpectrumCatalog(service, 'token', 'spectra', { ...filters, fileGroup: target?.fileGroup ?? '' }, target, current)

test('a replaced catalogue stops between pages even when the same group is reopened', async () => {
  const entered = Promise.withResolvers()
  const response = Promise.withResolvers()
  const offsets = []
  let generation = 1
  const service = {
    spectrumFiles: async () => [{ key: 'raw:test' }],
    async spectrumRecords(_token, _kind, _angle, offset) {
      offsets.push(offset)
      if (offset) { entered.resolve(); return response.promise }
      return generation === 1 ? Array.from({ length: 100 }, (_, i) => row(i)) : [row(8)]
    },
  }
  const prior = read(service, undefined, () => generation === 1)
  await entered.promise
  generation++
  const current = await read(service)
  response.resolve(Array.from({ length: 100 }, (_, i) => row(i + 100)))
  assert.equal(await prior, undefined)
  assert.deepEqual(current.records, [row(8)])
  assert.deepEqual(offsets, [0, 100, 0])
})

test('explicit record links scan by id, resolve their group, then read every page of that group', async () => {
  const calls = []
  const service = {
    spectrumFiles: async () => [{ key: 'raw:other' }, { key: 'raw:test' }],
    async spectrumRecords(_token, _kind, _angle, offset, query, _scope, group) {
      calls.push([offset, query, group])
      return offset ? [row(100)] : Array.from({ length: 100 }, (_, i) => row(99 - i))
    },
  }
  const result = await read(service, { fileGroup: '', recordId: 'raw:100' })
  assert.deepEqual(calls, [[0, 'raw:100', undefined], [100, 'raw:100', undefined], [0, '', 'raw:test'], [100, '', 'raw:test']])
  assert.equal(result.group, 'raw:test')
  assert.equal(result.records.length, 101)
  assert.equal(result.records[0].id, 'raw:0')
  const state = spectrumSelection(initialSelection, { type: 'catalog', ...result })
  assert.equal(state.selectedId, 'raw:100')
  const missing = await read(service, { fileGroup: 'raw:removed' })
  assert.equal(missing.missing, true)
  assert.equal(missing.group, '')
  assert.deepEqual(missing.records, [])
})

test('deep links by task resolve the actual source without silently opening the first unrelated group', async () => {
  const result = await read({
    spectrumFiles: async () => [{ key: 'raw:other' }, { key: 'raw:test' }],
    spectrumRecords: async (_token, _kind, _angle, _offset, _query, _scope, group) =>
      group === 'task:22' ? [row(7), row(6)] : [row(1), row(6), row(7)],
  }, { fileGroup: 'task:22' })
  assert.equal(result.group, 'raw:test')
  assert.equal(result.requestedId, 'raw:6')
})

test('session files retain batch order across repeated queue rows and old task links still focus their record', async () => {
  const key = 'session:abc:7:full_interval'
  const records = [1, 2, 4, 3].map(id => ({
    ...row(id, key), kind: 'sample', id: 'sample:' + id, repeat_index: id === 2 ? 1 : 0,
  }))
  const service = {
    spectrumFiles: async () => [{ key, record_count: records.length }],
    spectrumRecords: async (_token, _kind, _angle, _offset, _query, _scope, group) =>
      group === key ? records.slice() : records.slice(0, 2),
  }
  for (const fileGroup of [key, 'task:1']) {
    const result = await read(service, { fileGroup, recordId: 'sample:2' })
    assert.equal(result.group, key)
    assert.deepEqual(result.records, records)
    assert.equal(spectrumSelection(initialSelection, { type: 'catalog', ...result }).selectedId, 'sample:2')
  }
})

test('restore and refresh retain surviving records only, limiting exposure and resetting a missing priority', () => {
  const records = [row(1), row(2)]
  const restore = { ...initialSelection, selectedId: 'raw:2', overlayIds: ['raw:1', 'raw:3'], priorityId: 'raw:3',
    recordLocked: true, ccd: 5, exposureStart: 14, exposureEnd: 16 }
  const restored = spectrumSelection(initialSelection, { type: 'catalog', records, restore })
  assert.deepEqual(restored.overlayIds, ['raw:1'])
  assert.equal(restored.priorityId, 'raw:2')
  assert.deepEqual([restored.ccd, restored.exposureStart, restored.exposureEnd], [1, 12, 12])
  assert.equal(spectrumSelection(restored, { type: 'select', record: row(1), angle: 0 }), restored)
  const refreshed = spectrumSelection(restored, { type: 'catalog', records: [row(1)] })
  assert.equal(refreshed.selectedId, 'raw:1')
  assert.deepEqual(refreshed.overlayIds, [])
  assert.equal(refreshed.exposureStart, 1)
})

test('multi selection caps at eight, moves priority back on removal and clears overlays on single view', () => {
  const records = Array.from({ length: 9 }, (_, i) => row(i))
  let state = spectrumSelection(initialSelection, { type: 'catalog', records })
  for (const record of records) state = spectrumSelection(state, { type: 'overlay', id: record.id })
  assert.deepEqual(state.overlayIds, records.slice(1, 8).map(r => r.id))
  state = spectrumSelection(state, { type: 'priority', id: 'raw:5' })
  state = spectrumSelection(state, { type: 'overlay', id: 'raw:5' })
  assert.equal(state.priorityId, 'raw:0')
  state = spectrumSelection(state, { type: 'view', multi: false })
  assert.deepEqual(state.overlayIds, [])
  assert.equal(state.multiMode, 'single')
})


test('large raw files read complete pages without truncating later records', async () => {
  const calls = []
  const service = {
    spectrumFiles: async () => [{ key: 'raw:test', record_count: 1001 }],
    async spectrumRecords(_token, _kind, _angle, offset, _query, _scope, group, limit) {
      calls.push([group, offset, limit])
      return Array.from({ length: Math.min(limit, 1001 - offset) }, (_, i) => row(1000 - offset - i))
    },
  }
  const result = await read(service)
  assert.deepEqual(calls, [['raw:test', 0, 1000], ['raw:test', 1000, 1000]])
  assert.deepEqual(result.records.map(item => item.record_index), Array.from({ length: 1001 }, (_, i) => i))
})
