import assert from 'node:assert/strict'
import test from 'node:test'
import { limitSpectrumRange, stepSpectrumRange, ZOOM_IN, ZOOM_OUT } from '../frontend/src/components/spectrumZoom.ts'
import { captureViewport } from '../frontend/src/components/captureZoom.ts'
import { roundHalfEven } from '../frontend/src/components/legacyObservation.ts'
import { displayLines } from '../frontend/src/components/spectrumLineOrder.ts'
import { lineMagnification, lineViewport } from '../frontend/src/components/spectrumZoom.ts'

const full = { xMin: 1, xMax: 2049, yMin: -24, yMax: 1000 }

test('line choices pin the baseline, sort numerically, and leave method order and ties intact', () => {
  const rows = [1000, 99, 700, 99].map((wavelength_nm, id) => ({ id, wavelength_nm, line_type: id === 2 ? 'baseline' : 'analysis' }))
  assert.deepEqual(displayLines(rows).map(row => row.id), [2, 1, 3, 0])
  assert.deepEqual(rows.map(row => row.id), [0, 1, 2, 3])
})

test('line focus carries both ratios to a different CCD range and clamps near its edge', () => {
  const zoom = lineMagnification({ xMin: 300, xMax: 812, yMin: 232, yMax: 360 }, full)
  const next = { xMin: 1, xMax: 1025, yMin: 0, yMax: 800 }
  assert.deepEqual(lineViewport(next, zoom, 1020), { xMin: 769, xMax: 1025, yMin: 200, yMax: 300 })
})

test('axis steps double from fit, preserve their anchors, and stop at 32× and 1×', () => {
  let view = full
  for (const zoom of [2, 4, 8, 16, 32, 32]) {
    view = stepSpectrumRange(stepSpectrumRange(view, full, 'x', ZOOM_IN), full, 'y', ZOOM_IN)
    assert.equal(view.xMax - view.xMin, 2048 / zoom)
    assert.equal((view.xMin + view.xMax) / 2, 1025)
    assert.equal(view.yMax - view.yMin, 1024 / zoom)
    assert.equal(view.yMin, -24)
  }
  for (let step = 0; step < 6; step++) {
    view = stepSpectrumRange(stepSpectrumRange(view, full, 'x', ZOOM_OUT), full, 'y', ZOOM_OUT)
  }
  assert.deepEqual(view, full)
})

test('a tiny selection stays visible at the cap even on a data boundary', () => {
  const view = limitSpectrumRange({ xMin: 2048, xMax: 2049, yMin: 480, yMax: 481 }, full)
  assert.deepEqual(view, { xMin: 1985, xMax: 2049, yMin: 464.5, yMax: 496.5 })
  assert.deepEqual(stepSpectrumRange(view, full, 'y', ZOOM_IN), view)
  assert.equal(stepSpectrumRange(view, full, 'y', ZOOM_OUT).yMin, view.yMin)
})

// S24 / 2026-12-13-capture-buttons, old Win32 readings at 513 logical pixels.
const ccd = { xMin: 1, xMax: 2048, yMin: 0, yMax: 7527 }
const capture = state => captureViewport(ccd, 512.8, 0.6569, state)
const edges = ({ range }) => [range.xMin, range.xMax]

test('capture zoom follows the bitmap center through enlargement and reduction', () => {
  let view = capture()
  for (const expected of [[513,1537], [768,1280], [895,1150], [958,1085], [989,1052], [1005,1037]]) {
    assert.ok(view.controls.x.canEnlarge)
    view = capture(view.step('x', ZOOM_IN))
    assert.deepEqual(edges(view), expected)
  }
  assert.equal(view.controls.x.canEnlarge, false)
  for (const expected of [[989,1053], [957,1085], [893,1149], [765,1277], [509,1533], [1,2048]]) {
    view = capture(view.step('x', ZOOM_OUT))
    assert.deepEqual(edges(view), expected)
  }
  assert.equal(view.controls.x.canShrink, false)
})

test('capture presets use logical pixels, physical CCD spacing and the prior scroll limit', () => {
  const fit = capture()
  let view = capture(fit.step('x', ZOOM_IN))
  for (const [scale, end, anchored] of [[1,513,[513,1025]], [4,129,[384,512]], [10,781,[59,839]]]) {
    assert.deepEqual(edges(capture(fit.preset(scale))), [1, end])
    view = capture(view.preset(scale))
    assert.deepEqual(edges(view), anchored)
  }
})

test('capture has an absolute horizontal limit and an independent 100× vertical limit', () => {
  for (const width of [257, 513, 1025]) {
    let view = captureViewport(ccd, width, 0)
    for (let i = 0; i < 9; i++) view = captureViewport(ccd, width, 0, view.step('x', ZOOM_IN))
    assert.equal(view.range.xMax - view.range.xMin, (width - 1) / 16)
    assert.equal(view.controls.x.canEnlarge, false)
  }
  let view = capture()
  for (const expected of [3764, 1882, 941, 470, 235, 118, 75, 75]) {
    view = capture(view.step('y', ZOOM_IN))
    assert.equal(roundHalfEven(view.range.yMax), expected)
  }
  assert.equal(view.controls.y.canEnlarge, false)
  view = capture(view.step('y', ZOOM_OUT))
  assert.equal(roundHalfEven(view.range.yMax), 151)
  assert.equal(capture(view.preset(null)).state.yZoom, 50)
})

test('curve boxes preserve zero, strip boxes only change X, and switching bands reuses relative zoom', () => {
  const box = { xMin: 512.75, xMax: 1536.25, yMin: 1881.75, yMax: 5645.25 }
  const first = capture(capture().select(box, false, 322))
  assert.deepEqual(edges(first), [511, 1531])
  assert.equal(first.range.yMin, 0)
  assert.equal(roundHalfEven(first.range.yMax), 5663)
  const strip = capture(first.select({ ...box, xMin: 768, xMax: 1279 }, true))
  assert.ok(strip.range.xMin > first.range.xMin && strip.range.xMax < first.range.xMax)
  assert.equal(strip.range.yMax, first.range.yMax)
  const moved = capture(strip.pan(-0.125, 0))
  assert.ok(moved.range.xMin > strip.range.xMin)
  const next = captureViewport({ ...ccd, yMax: 4000 }, 512.8, 0.6569, moved.state)
  assert.deepEqual(edges(next), edges(moved))
  assert.equal(next.range.yMax / 4000, first.range.yMax / ccd.yMax)
})

test('capture zoom clamps to the physical minimum, never loses the last sample, and handles absent calibration', () => {
  const wide = state => captureViewport(ccd, 1537, 0.6569, state)
  const min = wide(wide().step('x', ZOOM_OUT))
  assert.equal(min.state.pitch, 0.6569)
  assert.equal(min.controls.x.canShrink, false)
  assert.ok(min.range.xMax > ccd.xMax)
  const uncalibrated = captureViewport(ccd, 513, 0)
  assert.equal(uncalibrated.controls.x.canShrink, false)
  assert.deepEqual(uncalibrated.preset(10), uncalibrated.state)
  const tiny = capture(capture().select({ xMin: 2046, xMax: 2048, yMin: 0, yMax: 1 }, false, 322))
  assert.equal(tiny.state.yZoom, 100)
  assert.equal(tiny.state.pitch, 16)
  assert.deepEqual(edges(capture(tiny.pan(-5, 0))), [2016, 2048])
})
