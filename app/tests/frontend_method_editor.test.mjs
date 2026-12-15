import assert from 'node:assert/strict'
import test from 'node:test'
import {
  appendImportedMethods, rebaseConditions, savedConditions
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

test('confirmed discard resets unchanged versions and uses the refreshed server values when they changed', () => {
  const draft = { ...baseline, pre_excitation_seconds: 5 }
  const reset = rebaseConditions(draft, baseline, previous, { ...previous, revision: 1 })
  assert.deepEqual(reset, baseline)
  assert.notEqual(reset.angle_exposures, baseline.angle_exposures)
  const updated = { ...baseline, pre_excitation_seconds: 3 }
  assert.deepEqual(rebaseConditions(draft, updated, previous, { ...previous, key: 'new' }), updated)
  assert.equal(rebaseConditions(draft, null, previous, { ...previous, key: 'missing' }), null)
})

test('line-only save omits method conditions, explicit condition changes normalize ranges without mutating originals', () => {
  assert.equal(savedConditions(baseline, false), undefined)
  const saved = savedConditions(baseline, true)
  assert.deepEqual(saved.angle_exposures, [{ ...baseline.angle_exposures[0], start_frame: 1, end_frame: 8 }])
  assert.equal(baseline.angle_exposures[0].start_frame, 2)
  assert.equal(baseline.angle_exposures[0].end_frame, 4)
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
