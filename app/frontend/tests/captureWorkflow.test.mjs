import assert from 'node:assert/strict'
import test from 'node:test'
import {
  bandSeries, captureClock, captureInterrupted, completedBand, prepareBandDraft, readActiveTurn
} from '../src/pages/acquisition/captureWorkflow.ts'

const source = {
  id: 2, status: 'completed', device_profile_id: 3, profile: { transport: 'simulator' },
  method_id: 4, method_version: 5, ccd_layout_id: 6, sampling_period_seconds: 1.25, pre_excitation_seconds: 2,
  capture_turn: { group: 'a', band_series: 'series', turn_index: 1, angle_deg: 27, multiple: true },
  capture_turns: [0, 1].map(turn_index => ({ id: turn_index + 1, turn_index, status: 'completed' })),
  condition: { band_name: 'old' }
}
const first = {
  ...source, id: 3, status: 'draft', condition: { band_name: '' },
  capture_turn: { ...source.capture_turn, group: 'b', turn_index: 0, angle_deg: 18 },
  capture_turns: [0, 1].map(turn_index => ({ id: turn_index + 3, turn_index, status: 'draft' }))
}
const second = { ...first, id: 4, capture_turn: { ...source.capture_turn, group: 'b' } }

test('simulated frames require the same explicitly started task and preserve the individual clocks', () => {
  const task = { ...source, status: 'burn' }
  assert.deepEqual(captureClock(task, 2, false), { remote: false, delay: 1250 })
  assert.deepEqual(captureClock({ ...task, status: 'pre_excitation' }, 2, false), { remote: false, delay: 2000 })
  assert.deepEqual(captureClock(task, 2, true), { remote: false, delay: 850 })
  assert.equal(captureClock(task, 1, false), null)
  assert.equal(captureClock(task, null, true), null)
  for (const status of ['paused', 'between_repeats', 'stopped', 'failed', 'completed'])
    assert.equal(captureClock({ ...task, status }, 2, false), null)
})

test('serial and active server sequences are read only and follow the current turn once', async () => {
  const expected = { remote: true, delay: 250 }
  assert.deepEqual(captureClock({ ...source, status: 'burn', profile: { transport: 'serial' } }, null, false), expected)
  assert.deepEqual(captureClock({ ...first, status: 'stopping', active_capture_id: 4 }, 3, true), expected)
  const calls = []
  const read = async id => {
    calls.push(id)
    return { id, active_capture_id: 4 }
  }
  assert.equal((await readActiveTurn(3, read)).id, 4)
  assert.deepEqual(calls, [3, 4])
  calls.length = 0
  await readActiveTurn(4, read)
  assert.deepEqual(calls, [4])
})

test('a band can continue only after all turns finish and the active capture clears', () => {
  assert.equal(completedBand(source), true)
  assert.equal(completedBand({ ...source, active_capture_id: 2 }), false)
  const blocked = { ...source, capture_turns: [{ id: 1, status: 'stopped' }, source.capture_turns[1]] }
  assert.equal(completedBand(blocked), false)
  assert.equal(captureInterrupted(blocked), true)
  assert.equal(captureInterrupted(source), false)
  assert.equal(bandSeries(source), bandSeries(first))
})

test('next band keeps empty names, starts on the first turn unless single-turn was explicit', async () => {
  const reads = []
  const read = async id => { reads.push(id); return second }
  const result = await prepareBandDraft(source, first, false, read, '', '色散')
  assert.equal(result.draft, first)
  assert.equal(result.mismatch, undefined)
  assert.deepEqual(reads, [])
  const single = await prepareBandDraft(source, first, true, read, '', '色散')
  assert.equal(single.draft, second)
  assert.equal(single.first, first)
  assert.equal(single.mismatch, undefined)
  assert.deepEqual(reads, [4])
  await assert.rejects(prepareBandDraft(source, first, true, async () => first, '', '色散'), /转角/)
  await assert.rejects(prepareBandDraft(source, { ...first, capture_turns: [] }, true, read, '', '色散'), /转角/)
})

test('draft setup and name checks protect both workflows, and retests can begin a separate series', async () => {
  const draft = { ...first, task_kind: 'evaporation', sample_kind: 'evaporation', sample_name: 'A' }
  const evaporation = { ...source, task_kind: 'evaporation', sample_kind: 'evaporation' }
  const check = async (task, name) => (await prepareBandDraft(evaporation, task, false, assert.fail, name, '蒸发')).mismatch
  assert.equal(await check(draft, 'A'), undefined)
  for (const changed of [{ device_profile_id: 7 }, { ccd_layout_id: 8 }, { method_version: 9 }, { status: 'burn' },
    { sample_name: 'B' }, { sample_kind: 'preheat' }, { active_capture_id: 3 }, { profile: { transport: 'serial' } }])
    assert.match(await check({ ...draft, ...changed }, 'A'), /未启动摄谱/)
  const other = { ...first, capture_turn: { ...first.capture_turn, band_series: 'other' } }
  assert.match(await check(other, undefined), /未启动摄谱/)
  assert.match(await check({ ...draft, task_kind: 'sample' }, undefined), /未启动摄谱/)
  assert.match((await prepareBandDraft(source, other, false, assert.fail, '', '色散')).mismatch, /未启动摄谱/)
  assert.equal((await prepareBandDraft(source, other, false, assert.fail, undefined, '色散')).mismatch, undefined)
})
