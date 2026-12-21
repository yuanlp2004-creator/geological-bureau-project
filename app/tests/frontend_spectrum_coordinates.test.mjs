import assert from 'node:assert/strict'
import test from 'node:test'
import { displayIntensity, spectrumCoordinate, wavelengthScale } from '../frontend/src/components/spectrumCoordinates.ts'

const samples = waves => waves.map((wavelength_nm, index) => ({ x:index+1, point:{wavelength_nm} }))

test('integer nm grid follows nonlinear calibration and fractional zoom boundaries', () => {
  const scale = wavelengthScale(samples([210, 212, 216, 222]), 1.5, 3.5)
  assert.deepEqual([scale.left, scale.right], [211, 219])
  assert.equal(scale.position(214), 2.5)
  assert.equal(scale.position(216), 3)
  const reverse = wavelengthScale(samples([222, 216, 212, 210]), 1.5, 3.5)
  assert.deepEqual([reverse.left, reverse.right], [219, 211])
  assert.equal(reverse.position(213), 2.75)
})

test('missing or ambiguous dispersion leaves a point axis', () => {
  for (const values of [[], [234], [0, 2], [220, null, 221], [220, NaN], [221, 221], [219, 222, 220]]) {
    assert.equal(wavelengthScale(samples(values), 1, 3), null)
  }
  assert.equal(spectrumCoordinate(2, 0, null), '坐标：0 · CCD 3 · 波长 —')
})

test('readout precision is independent of raw samples', () => {
  assert.equal(spectrumCoordinate(0, 2048, 324.753986), '坐标：2048 · CCD 1 · 波长 324.7540 nm')
  assert.equal(displayIntensity(491.28394), '491.3')
  assert.equal(displayIntensity(-1.6545), '-1.7')
})
