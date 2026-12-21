import assert from 'node:assert/strict'
import test from 'node:test'
import {
  appendImportedMethods, rebaseConditions, turnRanges
} from '../frontend/src/pages/methods/methodEditorState.ts'

const baseline = { frame_count: 8, exposure_mode: 'simple_mean', pre_excitation_seconds: 1,
  angle_exposures: [{ angle_deg: 4, start_frame: 2, end_frame: 4, storage_mode: 'averaged' }] }
const previous = { key: 'original', mode: baseline.exposure_mode, revision: 0 }

test('line-only reload keeps pending edits and updates an inferred exposure mode only when untouched', () => {
  const draft = { ...baseline, pre_excitation_seconds: 5 }
  assert.equal(rebaseConditions(draft, baseline, previous, previous), draft)
  const inferred = { ...baseline, exposure_mode: 'line_interval' }
  const next = { ...previous, mode: inferred.exposure_mode }
  assert.deepEqual(rebaseConditions(draft, inferred, previous, next), { ...draft, exposure_mode: 'line_interval' })
  const explicit = { ...draft, exposure_mode: 'line_interval' }
  assert.equal(rebaseConditions(explicit, inferred, previous, next), explicit)
})

test('line membership changes merge without reverting repeat counts or a locally reassigned line', () => {
  const turns = (a, b) => [{ angle_deg: 4, line_ids: a }, { angle_deg: 17, line_ids: b }]
  const before = { ...previous, turns: turns(['ref'], ['Cu', 'Ag']) }
  const after = { ...previous, turns: turns(['ref'], ['Cu', 'Fe']) }
  const draft = { ...baseline, sample_repeats: 7, angle_exposures: turns(['ref', 'Cu'], ['Ag']) }
  const saved = { ...baseline, sample_repeats: 2, angle_exposures: after.turns }
  assert.deepEqual(rebaseConditions(draft, saved, before, after),
    { ...draft, angle_exposures: turns(['ref', 'Cu'], ['Fe']) })
  assert.deepEqual(rebaseConditions(draft, saved, before, { ...after, revision: 1 }), saved)
  assert.deepEqual(draft.angle_exposures, turns(['ref', 'Cu'], ['Ag']))
})

test('confirmed discard resets unchanged versions and uses the refreshed server values when they changed', () => {
  const draft = { ...baseline, pre_excitation_seconds: 5 }
  const reset = rebaseConditions(draft, baseline, previous, { ...previous, revision: 1 })
  assert.deepEqual(reset, baseline)
  assert.notEqual(reset.angle_exposures, baseline.angle_exposures)
  const updated = { ...baseline, pre_excitation_seconds: 3 }
  assert.deepEqual(rebaseConditions(draft, updated, previous, { ...previous, key: 'new' }), updated)
  assert.equal(rebaseConditions(draft, null, previous, { ...previous, key: 'missing' }), null)
})

test('historical turn range survives changes to other settings, angle additions, and reverting a frame count', () => {
  const saved = baseline.angle_exposures[0]
  const added = { ...saved, angle_deg: 17 }
  const changed = turnRanges([added, saved], 12, baseline)
  assert.deepEqual(changed, [added, saved].map(row => ({ ...row, start_frame: 1, end_frame: 12 })))
  assert.deepEqual(turnRanges(changed, 8, baseline), [{ ...added, start_frame: 1, end_frame: 8 }, saved])
  assert.equal(saved.start_frame, 2)
  assert.equal(saved.end_frame, 4)
})

test('file import adds visible methods while preserving the selected version used by the dirty form', () => {
  const existing = { id: 5, status: 'active', latest_version: 1 }
  const extra = { id: 8, status: 'active', latest_version: 2 }
  const methods = appendImportedMethods([existing], [
    { ...existing, latest_version: 2 }, { id: 7, status: 'deleted' }, extra
  ])
  assert.deepEqual(methods, [existing, extra])
  assert.equal(methods[0], existing)
})
