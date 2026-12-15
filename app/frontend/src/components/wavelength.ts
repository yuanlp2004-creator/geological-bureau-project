// Keep in sync with backend/modules/wavelength.py via tests/fixtures/wavelength.json.
export function ccdLeftStep(ccd: number, pointsPerCcd: number, gaps: readonly number[]) {
  return ccd * pointsPerCcd + gaps.slice(0, ccd).reduce((sum, gap) => sum + gap, 0)
}

export function stepToWavelength(step: number, coefficients: readonly number[]): number | null {
  const [a, b, c] = coefficients
  if (!Number.isFinite(a) || !Number.isFinite(b) || !Number.isFinite(c)) return null
  const delta = step - c
  let wave: number
  if (b && Math.abs(a) < 1e-15 && Math.abs(a * delta) <= 1e-12 * b * b) {
    wave = delta / b
  } else {
    if (a === 0) return null
    const discriminant = b * b - 4 * a * (c - step)
    if (discriminant < 0 || !Number.isFinite(discriminant)) return null
    const root = Math.sqrt(discriminant)
    // Same cancellation error bound in nm as the backend.
    wave = b > 0 && b * Number.EPSILON > 2 * Math.abs(a) * 1e-11
      ? 2 * delta / (b + root)
      : (root - b) / (2 * a)
  }
  return Number.isFinite(wave) ? wave : null
}
