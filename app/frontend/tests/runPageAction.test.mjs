import assert from 'node:assert/strict'
import test from 'node:test'
import { runPageAction } from '../src/layout/runPageAction.ts'

test('only the current request may update the page, report failure or release busy state', async () => {
  let current = 0
  const busy = []
  const messages = []
  const results = []

  function start(request) {
    const id = ++current
    return runPageAction(
      message => messages.push(message),
      '读取失败',
      () => request.promise,
      result => results.push(result),
      { setBusy: value => busy.push(value), isCurrent: () => id === current },
    )
  }

  const staleSuccess = Promise.withResolvers()
  const staleFailure = Promise.withResolvers()
  const latest = Promise.withResolvers()
  const first = start(staleSuccess)
  const second = start(staleFailure)
  const third = start(latest)
  staleSuccess.resolve('旧结果')
  staleFailure.reject(new Error('旧请求失败'))
  await Promise.all([first, second])
  assert.deepEqual(results, [])
  assert.deepEqual(messages, [])
  assert.deepEqual(busy, [true, true, true])

  latest.resolve('新结果')
  await third
  assert.deepEqual(results, ['新结果'])
  assert.deepEqual(busy, [true, true, true, false])
})
