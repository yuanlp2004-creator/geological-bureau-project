import assert from 'node:assert/strict'
import test from 'node:test'
import { readCmtOpen } from '../frontend/src/api/cmtOpening.ts'

const preview = { source_sha256: 'source', sample_name: '岩样一', band_id: 3, ccd_index: 1,
  exposure: { start: 1, end: 2 }, values: [1, 2, 3] }
const result = { run_id: 'confirmed', source_sha256: 'source', record_ids: [12] }
const line = (type, data) => JSON.stringify({ type, data }) + '\n'
const streamed = body => new Response(body, { headers: { 'Content-Type': 'application/x-ndjson' } })

test('split UTF-8 and JSON lines expose the actual preview before the save result', async () => {
  const { readable, writable } = new TransformStream()
  const writer = writable.getWriter()
  const encoder = new TextEncoder()
  const received = []
  let saved = false
  const pending = readCmtOpen(streamed(readable), value => received.push(value)).then(value => {
    saved = true
    return value
  })
  for (const byte of encoder.encode(line('preview', preview))) await writer.write(Uint8Array.of(byte))
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(received, [preview])
  assert.equal(saved, false)
  await writer.write(encoder.encode(line('opened', result)))
  await writer.close()
  assert.deepEqual(await pending, result)
})

test('late failures and truncated streams never report that a file was saved', async () => {
  const first = line('preview', preview)
  await assert.rejects(readCmtOpen(streamed(first + line('error', { message: '暗帧长度不符' })), () => {}), /暗帧长度不符/)
  for (const tail of ['', '{"type":"opened"', line('opened', {}), 'bad json\n']) {
    await assert.rejects(readCmtOpen(streamed(first + tail), () => {}), /未能确认/)
  }
})

test('ordinary JSON and repeated opens work without any preview', async () => {
  const reject = () => assert.fail('Unexpected preview')
  assert.deepEqual(await readCmtOpen(Response.json(result), reject), result)
  assert.deepEqual(await readCmtOpen(streamed(line('opened', result)), reject), result)
})

test('partial legacy writes carry the same unknown outcome for JSON and streaming servers', async () => {
  const unknown = () => Object.assign(new Error('未能确认操作结果'), { code: 'request_outcome_unknown' })
  for (const response of [new Response('{"run_id":'), Response.json({}), streamed('{"type":"opened"')]) {
    await assert.rejects(readCmtOpen(response, assert.fail, undefined, unknown), { code: 'request_outcome_unknown' })
  }
})


test('a header can update progress but a late failure never produces an opened file', async () => {
  const received = []
  const body = line('header', { sample_name: '岩样一', band_id: 3 })
    + line('error', { message: '谱带校验失败' })
  await assert.rejects(readCmtOpen(streamed(body), assert.fail, (...fields) => received.push(fields)), /谱带校验失败/)
  assert.deepEqual(received, [['岩样一', 3]])
  await assert.rejects(readCmtOpen(streamed(body), assert.fail), /未能确认/)
})
