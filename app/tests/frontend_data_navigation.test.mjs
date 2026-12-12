import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { entryForPage, navigationAvailability, navigationEntries } from '../frontend/src/navigation.ts'

const capabilities = JSON.parse(readFileSync(new URL('../manifest.generated.json', import.meta.url), 'utf8')).modules
const dataEntries = permissions => navigationEntries(capabilities, permissions).filter(item => item.group === 'data')

test('data processing exposes two tasks and keeps partial read roles reachable', () => {
  assert.deepEqual(dataEntries(['postprocessing.read']).map(item => item.label), ['重新计算', '打印与导出'])
  assert.deepEqual(dataEntries(['reports.read']).map(item => item.label), ['打印与导出'])
  assert.deepEqual(dataEntries(['analysis.read']).map(item => item.label), ['打印与导出'])
  assert.deepEqual(dataEntries([]), [])
})

test('device links match the allowed tabs, including settings-only access', () => {
  const links = permissions => navigationEntries(capabilities, permissions).filter(item => item.page === 'acquisition')
  assert.deepEqual(links(['settings.read']).map(item => item.label), ['设备连接'])
  assert.deepEqual(links(['mercury-calibration.read']), [])
  const devices = links(['devices.read'])
  assert.deepEqual(devices.map(item => item.label), ['设备连接', '调试对中'])
  assert.equal(entryForPage(devices, 'acquisition')?.view, 'device')
  assert.equal(entryForPage(devices, 'acquisition', 'alignment')?.label, '调试对中')
})

test('capture descriptions keep the existing current-method requirements', () => {
  const entries = navigationEntries(capabilities, ['acquisition.read', 'dispersion.read'])
    .filter(item => item.section_label === '摄谱与校准')
  assert.deepEqual(entries.map(item => item.label), ['色散摄谱', '蒸发摄谱', '样品摄谱'])
  assert.deepEqual(entries.map(item => navigationAvailability(item, null).reason),
    [null, '请先选择已发布的当前方法', '请先选择已发布的当前方法'])
})
