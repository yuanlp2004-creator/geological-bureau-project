import assert from 'node:assert/strict'
import test from 'node:test'
import { availableSnapshots, changeSelection, curvesByLine, initialSelection } from '../frontend/src/pages/postprocessing/recalculationSelection.ts'

const curve = (id, line_id, method_version_id = 1, calculation_profile = 'legacy_2_0_2') =>
  ({ id, line_id, method_version_id, calculation_profile })
const options = { curve_snapshots: [
  curve(9, 'Cu'), curve(8, 'Pb'), curve(7, 'Cu'), curve(6, 'Zn'), curve(5, 'Cu', 2), curve(4, 'Cu', 1, 'modern_v1')
] }
const state = { ...initialSelection, methodVersionId: 1, selectedSources: ['sample:3'], selectedCurves: [7] }
const available = availableSnapshots(options, state)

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
