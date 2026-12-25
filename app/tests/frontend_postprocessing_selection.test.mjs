import assert from 'node:assert/strict'
import test from 'node:test'
import { availableSnapshots, changeSelection, curvesByLine, initialSelection, pdtStatus, selectPdt, unloadedChoices } from '../frontend/src/pages/postprocessing/recalculationSelection.ts'

const curve = (id, line_id, method_version_id = 1, calculation_profile = 'legacy_2_0_2') =>
  ({ id, line_id, method_version_id, calculation_profile })
const options = { curve_snapshots: [
  curve(9, 'Cu'), curve(8, 'Pb'), curve(7, 'Cu'), curve(6, 'Zn'), curve(5, 'Cu', 2), curve(4, 'Cu', 1, 'modern_v1')
] }
const state = { ...initialSelection, methodVersionId: 1, selectedSources: ['sample:3'], selectedCurves: [7] }
const available = availableSnapshots(options, state)

test('refresh identifies unloaded selections and mixed acquisition versions cannot share curves', () => {
  const catalog = { ...options, sources: [
    { id: 'sample:3', kind: 'sample', method_version_id: 1 },
    { id: 'sample:4', kind: 'sample', method_version_id: 2 },
  ] }
  const earlier = { ...state, selectedSources: ['sample:3', 'result:1'], selectedCurves: [7, 1] }
  assert.deepEqual(unloadedChoices(catalog, earlier), { sources: ['result:1'], curves: [1] })
  assert.deepEqual(unloadedChoices(catalog, state), { sources: [], curves: [] })
  assert.equal(pdtStatus(catalog, state).issue, '')
  assert.match(pdtStatus(catalog, { ...state, methodVersionId: 2 }).issue, /采集时/)
  const mixed = { ...state, selectedSources: ['sample:3', 'sample:4'] }
  assert.match(pdtStatus(catalog, mixed).issue, /不同方法版本/)
  assert.deepEqual(availableSnapshots(catalog, mixed), [])
})

test('opening PDT selects a compatible version and one eligible curve per line, never another method', () => {
  const standard = (id, line) => ({ ...curve(id, line, 32), curve_source: 'method_standards' })
  const catalog = {
    sources: [{ id: 'result:2', pdt_versions: [33, 32] }, { id: 'result:3', pdt_versions: [], pdt_issue: '曝光不一致' }],
    curve_snapshots: [curve(13, 'Ag', 10), curve(12, 'B', 32), curve(11, 'B', 32),
      standard(-1, 'B'), standard(-2, 'Sn'), standard(-3, 'Ag')]
  }
  const opened = selectPdt(catalog, { ...state, profile: 'modern_v1', selectedSources: ['result:2'] }, true)
  assert.equal(opened.methodVersionId, 32)
  assert.equal(opened.profile, 'legacy_2_0_2')
  assert.deepEqual(opened.selectedCurves, [12, -2, -3])
  assert.deepEqual(availableSnapshots(catalog, { ...opened, methodVersionId: 10 }), [])
  const blocked = selectPdt(catalog, { ...opened, selectedSources: ['result:3'] }, true)
  assert.deepEqual(blocked.selectedCurves, [])
  assert.equal(pdtStatus(catalog, blocked).issue, '曝光不一致')
  assert.deepEqual(selectPdt(catalog, { ...opened, selectedSources: ['sample:4'] }, true).selectedCurves, [12])
  const twoLibraries = { ...catalog, methods: [{ method_id: 1, method_version_id: 32 }, { method_id: 2, method_version_id: 33 }] }
  const ambiguous = selectPdt(twoLibraries, opened, true)
  assert.equal(ambiguous.methodVersionId, undefined)
  assert.deepEqual(ambiguous.selectedCurves, [])
  assert.match(pdtStatus(twoLibraries, ambiguous).issue, /多个旧方法/)
  assert.deepEqual(selectPdt(twoLibraries, { ...ambiguous, methodVersionId: 32 }, false).selectedCurves, [12, -2, -3])
})

test('visible-source select all is idempotent, invert leaves the hidden rows selected', () => {
  const visible = { type: 'sources', ids: ['result:9', 'sample:2'], invert: false }
  const added = changeSelection(state, visible)
  assert.deepEqual(added.selectedSources, ['sample:3', 'result:9', 'sample:2'])
  assert.deepEqual(changeSelection(added, visible), added)
  assert.deepEqual(changeSelection(added, { ...visible, invert: true }), state)
})

test('curve selection is exclusive per line, invert and next-line preserve the original list order', () => {
  assert.deepEqual(available.map(c => c.id), [9, 8, 7, 6])
  assert.deepEqual([...curvesByLine(available).values()].map(c => c.id), [6, 9, 8])
  const replacement = { type: 'curve', curve: available[0], available }
  const latest = changeSelection(state, replacement)
  assert.deepEqual(latest.selectedCurves, [9])
  assert.deepEqual(changeSelection(latest, replacement).selectedCurves, [])
  const all = { type: 'curves', available, invert: false }
  assert.deepEqual(changeSelection(state, all).selectedCurves, [6, 9, 8])
  assert.deepEqual(changeSelection(state, { ...all, invert: true }).selectedCurves, [6, 8])
})

test('method and profile changes clear incompatible curves without losing source IDs', () => {
  const method = changeSelection(state, { type: 'method', id: 2 })
  assert.deepEqual(availableSnapshots(options, method).map(c => c.id), [5])
  const modern = changeSelection(state, { type: 'profile', profile: 'modern_v1' })
  assert.deepEqual(availableSnapshots(options, modern).map(c => c.id), [4])
  for (const next of [method, modern]) {
    assert.deepEqual(next.selectedCurves, [])
    assert.deepEqual(next.selectedSources, ['sample:3'])
  }
  const opened = { type: 'opened', ids: ['result:42'] }
  assert.deepEqual(changeSelection(state, opened).selectedCurves, [7])
  assert.deepEqual(changeSelection({ ...modern, selectedCurves: [4] }, opened), {
    ...initialSelection, methodVersionId: 1, selectedSources: ['result:42']
  })
})

test('work-file intensity follows the original subset order and curves, and clears on incompatible input', () => {
  const sources = ['sample:3', 'sample:2']
  const intensityFile = { runId: 42, sources }
  const opened = { ...state, selectedSources: sources, intensityFile }
  const subset = changeSelection(opened, { type: 'sources', ids: ['sample:3'], invert: true })
  assert.deepEqual(subset.selectedSources, ['sample:2'])
  assert.equal(subset.intensityFile, intensityFile)
  assert.deepEqual(changeSelection(subset, { type: 'sources', ids: ['sample:3'], invert: false }), opened)
  assert.equal(changeSelection(opened, { type: 'curve', curve: available[0], available }).intensityFile, intensityFile)
  for (const action of [
    { type: 'sources', ids: ['sample:4'], invert: false },
    { type: 'method', id: 2 }, { type: 'profile', profile: 'modern_v1' },
    { type: 'opened', ids: ['result:1'] },
  ]) assert.equal(changeSelection(opened, action).intensityFile, undefined)
})
