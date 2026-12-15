import type { SpectrumAxis, SpectrumViewRange } from './spectrumZoom'

export type CaptureScale = 1 | 4 | 10
export type CaptureZoom = {
  // The old CCD image scrolls in logical screen pixels. Keep its unrounded
  // magnification separate from the integer point numbers on the two labels.
  pitch: number | null
  offset: number
  scale: CaptureScale | null
  yZoom: number
  yOffset: number
}

const initial: CaptureZoom = { pitch: null, offset: 0, scale: null, yZoom: 1, yOffset: 0 }
const MAX_PITCH = 16
const MAX_Y = 100
const clamp = (value: number, min: number, max: number) => Math.max(min, Math.min(max, value))

/** FmView and uZoom use the distance between the first and last logical pixels. */
export function captureViewport(full: SpectrumViewRange, width: number, tenPitch: number, saved: CaptureZoom = initial) {
  const pixels = Math.max(2, Math.round(width))
  const extent = pixels - 1
  const half = Math.floor(pixels / 2)
  const count = full.xMax - full.xMin + 1
  const fit = extent / (count - 1)
  const physical = Math.min(MAX_PITCH, tenPitch)
  const min = physical > 0 ? Math.min(fit, physical) : fit
  const pitch = saved.scale === 10 && physical > 0 ? physical : saved.pitch ?? fit
  const offset = saved.pitch ? saved.offset * pitch / saved.pitch : 0
  const spanY = full.yMax - full.yMin
  const maxOffset = Math.max(0, Math.round((count - 1) * pitch) - extent)
  const state = {
    ...saved,
    pitch: saved.pitch === null ? null : pitch,
    offset: clamp(offset, 0, maxOffset),
    yOffset: clamp(saved.yOffset, 0, 1 - 1 / saved.yZoom),
  }
  // The bitmap width and screen-to-point conversion are integral. At compressed
  // scales use the nearest sample, at larger scales count complete intervals.
  const bitmapPitch = Math.max(1, Math.floor(count * pitch)) / count
  const pointAt = (x: number) => Math.floor((state.offset + x) / bitmapPitch)
  const intervals = extent / bitmapPitch
  const span = pitch === fit ? count - 1
    : Math.max(1, Math.round(bitmapPitch) <= 1 ? Math.round(intervals) : Math.floor(intervals))
  const start = state.offset === maxOffset ? count - 1 - span : pitch < 1 ? Math.round(state.offset / bitmapPitch) : pointAt(0)
  const xMin = full.xMin + clamp(start, 0, Math.max(0, count - 1 - span))
  const yMin = full.yMin + state.yOffset * spanY
  const range = { xMin, xMax: xMin + span, yMin, yMax: yMin + spanY / state.yZoom }
  const controls = {
    x: { canEnlarge: pitch < MAX_PITCH, canShrink: pitch > min },
    y: { canEnlarge: state.yZoom < MAX_Y, canShrink: state.yZoom > 1 }
  }

  function center(point: number): CaptureZoom {
    return { ...state, offset: Math.round((point - full.xMin) * pitch) - half }
  }

  // Direct ZoomX assignments (presets and shrinking) move the existing
  // scrollbar before the new bitmap is laid out. ZoomAt uses the new image.
  function preset(scale: CaptureScale | null, next = scale === 10 ? physical : scale): CaptureZoom {
    if (next == null) return { ...state, pitch: null, offset: 0, scale: null }
    if (!(next > 0)) return state
    const previousLimit = Math.max(0, Math.round(count * pitch) - pixels)
    const target = state.offset > 0 ? Math.round((state.offset + half) * next / pitch) - half : 0
    return { ...state, scale, pitch: next, offset: clamp(target, 0, previousLimit) }
  }

  function zoomAt(centerPixel: number, next: number): CaptureZoom {
    const target = Math.min(next, MAX_PITCH)
    return { ...state, scale: null, pitch: target, offset: Math.floor(pointAt(centerPixel) * target) - half }
  }

  function step(axis: SpectrumAxis, factor: number): CaptureZoom {
    if (axis === 'y') return { ...state, yZoom: clamp(state.yZoom / factor, 1, MAX_Y) }
    if (factor < 1) return controls.x.canEnlarge ? zoomAt(half, pitch / factor) : state
    const target = Math.max(min, pitch / factor)
    return preset(null, target === fit ? null : target)
  }

  function select(box: SpectrumViewRange, strip = false, height?: number): CaptureZoom {
    // The ImageEn curve selection ends on the last included bitmap pixel.
    const left = Math.floor((box.xMin - xMin) / span * pixels)
    const right = Math.floor((box.xMax - xMin) / span * pixels) - (strip ? 0 : 1)
    const horizontal = zoomAt(Math.floor((left + right) / 2), pitch * extent / Math.max(1, right - left))
    if (strip || box.yMax <= 0) return horizontal
    // FmView.IenCurveZoomSelect maps the top row to the area between
    // the first drawable row (1) and the zero baseline (height - 2).
    let upper = box.yMax
    if (height && height > 3) {
      const rows = Math.round(height)
      const top = Math.floor((range.yMax - upper) / (range.yMax - yMin) * rows)
      upper = yMin + (range.yMax - yMin) * clamp(rows - 2 - top, 1, rows - 3) / (rows - 3)
    }
    const yZoom = clamp(spanY / Math.max(upper, spanY / MAX_Y), 1, MAX_Y)
    return { ...horizontal, yOffset: -full.yMin / spanY, yZoom }
  }

  function pan(x: number, y: number): CaptureZoom {
    return { ...state, offset: state.offset - x * extent, yOffset: state.yOffset + y / state.yZoom }
  }

  return { state, controls, range, center, preset, step, pan, select }
}
