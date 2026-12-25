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
