import assert from 'node:assert/strict'
import test from 'node:test'
import { chronologicalIds, insertSample, orderSelection } from '../src/components/sampleOrder.ts'
import { captureRecords } from '../src/pages/acquisition/captureRecords.ts'

test('supplementary samples insert on either edge without duplicates or accidental removal', () => {
  const ids = [1, 2, 3]
  assert.deepEqual(insertSample(ids, 3, 2, false), [1, 3, 2])
  assert.deepEqual(insertSample(ids, 3, 1, true), [1, 3, 2])
  assert.deepEqual(insertSample(ids, 1, 3, true), [2, 3, 1])
  assert.equal(insertSample(ids, 2, 1, true), null)
  assert.equal(insertSample(ids, 3, 9, false), null)
  assert.deepEqual(ids, [1, 2, 3])
})

test('manual order is shared by capture and file selection, with chronological restore and hidden rows excluded', () => {
  const samples = [1, 2, 3, 4].map(id => ({
    id, task_id: 1, sample_kind: 'test', finalized: true, status: 'completed', bands: [{}],
    sample_order: [2, 3, 1, 4][id - 1], completed_at: '2026-12-23T10:00:0' + (4 - id) + 'Z', sample_hidden: id === 4,
  }))
  const { completed } = captureRecords({ task_kind: 'sample', id: 1, samples }, [])
  assert.deepEqual(completed.map(row => row.id), [3, 1, 2])
  assert.deepEqual(orderSelection([2, 3, 1], completed), [3, 1, 2])
  assert.deepEqual(chronologicalIds(completed), [3, 2, 1])
  assert.deepEqual(orderSelection([2, 99, 3], completed), [3, 2, 99])
})
