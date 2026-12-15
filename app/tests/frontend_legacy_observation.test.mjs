import assert from 'node:assert/strict'
import test from 'node:test'
import { nudgeStandardIntensity, parseCcdCoordinate, roundHalfEven, legacyGray } from '../frontend/src/components/legacyObservation.ts'
import { formatSpectrumTime } from '../frontend/src/components/dateFormat.ts'

test('spectrum timestamps use the application zone only for explicit instants', () => {
  const dataset = {}
  globalThis.document = { documentElement: { dataset } }
  try {
    assert.equal(formatSpectrumTime('2026-12-14T07:13:06.100+00:00'), '2026-12-14 15:13:06')
    assert.equal(formatSpectrumTime('2026-12-14T16:00:01Z'), '2026-12-15 00:00:01')
    assert.equal(formatSpectrumTime('2014-10-29T17:24:43.7960000', 'raw'), '2014-10-29 17:24:43')
    assert.equal(formatSpectrumTime('2019-04-21T18:42:06.203+00:00', 'result'), '2019-04-21 18:42:06')
    dataset.timezone = 'UTC'
    assert.equal(formatSpectrumTime('2026-12-14T15:13:06+08:00'), '2026-12-14 07:13:06')
    assert.equal(formatSpectrumTime('2014-10-29 15:13:06'), '2014-10-29 15:13:06')
    assert.equal(formatSpectrumTime(null), '')
    assert.equal(formatSpectrumTime(undefined), '')
  } finally {
    delete globalThis.document
  }
})

test('old blank-time conversion uses Delphi even rounding', () => {
  assert.equal(roundHalfEven(9 / 2), 4)
  assert.equal(roundHalfEven(11 / 2), 6)
  assert.equal(roundHalfEven(8 / 1), 8)
  assert.equal(roundHalfEven(8 / 2), 4)
})
test('CCD coordinates use one-based input and reject invalid coordinates', () => {
  assert.deepEqual(parseCcdCoordinate('2,123'), { ccd: 1, point: 122 })
  assert.deepEqual(parseCcdCoordinate('(2,123)'), { ccd: 1, point: 122 })
  assert.equal(parseCcdCoordinate('0,1'), null)
  assert.equal(parseCcdCoordinate('2,1.5'), null)
  assert.equal(parseCcdCoordinate('(2,123'), null)
})
test('ruler uses per-pixel transformed range rather than adding one or five', () => {
  assert.equal(nudgeStandardIntensity(10, [10, 100], false, 90, 1, 1), 11)
  assert.equal(nudgeStandardIntensity(10, [10, 100], false, 90, 5, 1), 15)
  assert.ok(Math.abs(nudgeStandardIntensity(1, [1, 100], true, 100, 1, 1) - 100 ** 0.01) < 1e-12)
  assert.equal(nudgeStandardIntensity(1, [1, 100], false, 1, 5, -1), 1)
})

test('legacy display grayscale follows square-root contrast and minimum drawing maximum',()=>{
  assert.equal(legacyGray(0,5000),255)
  assert.equal(legacyGray(1250,5000),127)
  assert.equal(legacyGray(5000,5000),0)
  assert.equal(legacyGray(-1,5000),255)
  assert.equal(legacyGray(5000,1000),0)
})
