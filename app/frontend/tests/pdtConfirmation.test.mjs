import assert from 'node:assert/strict'
import test from 'node:test'
import { pdtConfirmation } from '../src/pages/postprocessing/pdtConfirmation.ts'

const source = (id, measure_time, format = 'pdt', kind = 'result') => ({ id, label: id, measure_time, format, kind })
const options = {
  methods: [
    { method_version_id: 1, legacy_modified_at: { value: '2026-12-15T09:00:00+09:00' } },
    { method_version_id: 2, legacy_modified_at: '2026-12-01T00:00:00' },
  ],
  sources: [
    source('旧记录', '2026-12-14T23:59:59', 'PDT'),
    source('同时', '2026-12-15T00:00:00Z'),
    source('新记录', '2026-12-15T00:01:00'),
    source('无时间', null),
    source('结果文件', null, 'dat'),
    source('样品', null, null, 'sample'),
  ]
}

test('未选择来源、DAT 和采集样品无需核对 PDT', () => {
  assert.deepEqual(pdtConfirmation(options, [], 1), [])
  assert.deepEqual(pdtConfirmation(options, ['样品', '结果文件'], 1), [])
})

test('按当前方法的 UTC 时间逐条判断，时间未知时保留确认路径', () => {
  assert.deepEqual(pdtConfirmation(options, ['旧记录', '同时', '新记录', '无时间'], 1),
    ['旧记录（早于方法修改）', '无时间（时间待核对）'])
  assert.deepEqual(pdtConfirmation(options, ['旧记录'], 2), [])
  assert.deepEqual(pdtConfirmation(options, ['新记录'], 3), ['新记录（时间待核对）'])
})
