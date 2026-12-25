import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { helpIllustrations } from '../src/pages/help/helpIllustrations.ts'

test('offline help illustrations use the bundled PNGs at their actual dimensions', () => {
  const manual = readFileSync(new URL('../../backend/modules/offline_help.py', import.meta.url), 'utf8')
  const keys = new Set(Array.from(manual.matchAll(/\]\(help:([a-z0-9-]+)\)/g), match => match[1]))
  assert.deepEqual(keys, new Set(Object.keys(helpIllustrations)))
  for (const key of keys) {
    const { src, width, height } = helpIllustrations[key]
    const file = new URL(`../src/assets/help/${key}.png`, import.meta.url)
    assert.equal(src, file.href)
    const png = readFileSync(file)
    assert.equal(png.toString('ascii', 12, 16), 'IHDR', key)
    assert.deepEqual([width, height], [png.readUInt32BE(16), png.readUInt32BE(20)], key)
  }
})
