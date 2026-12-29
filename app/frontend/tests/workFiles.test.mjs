import test from 'node:test'
import assert from 'node:assert/strict'
import { combineSamples } from '../src/api/workFiles.ts'

test('GSAMP files from a common method form a single selection and keep warnings', () => {
  const one = { sample_ids: [3], method_version_id: 4, warning: '样号已更新' }
  const two = { ...one, sample_ids: [9] }
  assert.deepEqual(combineSamples([one, two]), { ...one, sample_ids: [3, 9] })
  assert.throws(() => combineSamples([one, one]), /重复/)
  assert.throws(() => combineSamples([one, { ...two, method_version_id: 5 }]), /方法版本/)
  assert.throws(() => combineSamples(Array(201).fill(one)), /200/)
})

test('native batch files retain all repeats, including oversized batches opened for selection', () => {
  const batch = { method_version_id: 4, sample_ids: [1, 2, 4, 3], file_group: 'session:abc:4:averaged' }
  assert.deepEqual(combineSamples([batch]).sample_ids, batch.sample_ids)
  assert.throws(() => combineSamples([batch, { ...batch, sample_ids: [4] }]), /重复/)
  const large = { ...batch, sample_ids: Array.from({ length: 201 }, (_, i) => i + 1) }
  assert.deepEqual(combineSamples([large]).sample_ids, large.sample_ids)
})
