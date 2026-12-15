import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { ccdLeftStep, stepToWavelength } from '../frontend/src/components/wavelength.ts'

const examples = JSON.parse(readFileSync(new URL('./fixtures/wavelength.json', import.meta.url), 'utf8'))

test('capture and analysis wavelength projections match the backend golden cases', () => {
  for (const { case: name, coefficients, point, ccd = 0, gaps = [], nm, exact } of examples) {
    const step = ccdLeftStep(ccd, 2048, gaps) + point
    const wave = stepToWavelength(step, coefficients)
    if (nm === null || exact) assert.equal(wave, nm, name)
    else assert.ok(wave !== null && Math.abs(wave - nm) < 1e-10, name)
  }
  assert.equal(stepToWavelength(0, [0, Infinity, 1]), null)
  assert.equal(stepToWavelength(NaN, [0, 1, 0]), null)
})

test('standard CCD coordinates preserve the SpecDirect operation order', () => {
  const { coefficients, gaps } = examples.find(example => example.ccd === 4)
  const [a, b, c] = coefficients
  for (let ccd = 0; ccd < 5; ccd++) {
    const left = ccdLeftStep(ccd, 2048, gaps)
    for (let point = 0; point < 2048; point++) {
      const step = left + point
      const expected = (Math.sqrt(b * b - 4 * a * (c - step)) - b) / (2 * a)
      assert.equal(stepToWavelength(step, coefficients), expected)
    }
  }
})
