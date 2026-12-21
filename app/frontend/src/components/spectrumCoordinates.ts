type Sample = { x: number; point: { wavelength_nm?: number | null } }

export function validWave(nm: number | null | undefined): nm is number {
  return nm != null && Number.isFinite(nm) && nm > 0
}

// Keep the detector grid for selection, zoom and markers. Only project tick positions.
export function wavelengthScale(data: readonly Sample[], xStart: number, xEnd: number) {
  const first = data[0], last = data[data.length - 1]
  if (!first || !last || data.length < 2 || xEnd <= first.x || xStart >= last.x) return null
  const waves: number[] = []
  let direction = 0
  for (const [i, sample] of data.entries()) {
    const nm = sample.point.wavelength_nm
    if (!validWave(nm) || !Number.isFinite(sample.x)) return null
    if (i) {
      const sign = Math.sign(nm - waves[i - 1])
      if (!sign || (direction && direction !== sign) || sample.x <= data[i - 1].x) return null
      direction = sign
    }
    waves.push(nm)
  }
  function interpolate(value: number, from: (index: number) => number, to: (index: number) => number) {
    let lo = 0, hi = data.length - 1
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1
      if (from(mid) <= value) lo = mid
      else hi = mid
    }
    return to(lo) + (to(hi) - to(lo)) * ((value - from(lo)) / (from(hi) - from(lo)))
  }
  const x = (i: number) => data[i].x
  const nm = (i: number) => waves[i]
  const left = interpolate(Math.max(xStart, first.x), x, nm)
  const right = interpolate(Math.min(xEnd, last.x), x, nm)
  return { left, right, position: (wave: number) => interpolate(direction * wave, i => direction * nm(i), x) }
}

const intensity = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 })
export function displayIntensity(value: number) {
  return intensity.format(value)
}

export function spectrumCoordinate(ccd: number | undefined, point: number, wave?: number | null) {
  return `坐标：${point}${ccd == null ? '' : ` · CCD ${ccd + 1}`} · 波长 ${validWave(wave) ? wave.toFixed(4) + ' nm' : '—'}`
}
