import assert from 'node:assert/strict'
import test from 'node:test'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import vm from 'node:vm'

const require = createRequire(new URL('../frontend/package.json', import.meta.url))
const ts = require('typescript')
const source = readFileSync(new URL('../frontend/src/api/client.ts', import.meta.url), 'utf8')
const code = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 }
}).outputText

function transport(fetch, { desktop = true, timeout = false, onTimer, runtime } = {}) {
  const exports = {}
  vm.runInNewContext(code, {
    exports,
    require: () => ({
      desktopRuntime: runtime ?? (async () => (desktop ? { api_base: 'http://localhost', process_key: 'test' } : null))
    }),
    fetch,
    Response,
    ReadableStream,
    AbortController,
    Headers,
    DOMException,
    Error,
    window: { setTimeout: (fn, ms) => { onTimer?.(ms); return setTimeout(fn, timeout && ms === 8000 ? 1 : ms) }, clearTimeout }
  })
  return exports
}

test('live API requests bypass WebView2 disk cache, including after a restart', async () => {
  const calls = []
  const { requestRaw } = transport(async (url, init) => {
    calls.push([url, init.cache])
    return { ok: true, status: 200 }
  })
  await requestRaw('/diagnostics')
  await requestRaw('/messages', { cache: 'force-cache' })
  assert.deepEqual(calls, [
    ['http://localhost/diagnostics', 'no-store'],
    ['http://localhost/messages', 'no-store'],
  ])
})

test('a command whose response is lost is sent only once', async () => {
  let writes = 0
  const { requestRaw } = transport(async () => {
    writes++
    throw new TypeError('response lost after commit')
  })
  await assert.rejects(requestRaw('/create', { method: 'POST' }), { code: 'request_outcome_unknown' })
  assert.equal(writes, 1)
})

test('bodyless responses from WebView2 do not wrap an empty stream or try to parse JSON', async () => {
  for (const [method, status] of [['POST', 204], ['POST', 205], ['HEAD', 200]]) {
    const { request } = transport(async () => ({
      ok: true, status, body: new ReadableStream({ start(controller) { controller.close() } }),
      json() { assert.fail('No body to parse') }
    }))
    assert.equal(await request('/exit', { method }), undefined)
  }
})

test('cancellation and timeout apply to the body after headers, including raw streams', async () => {
  let signal
  const { requestRaw, request } = transport(async (_url, init) => {
    signal = init.signal
    return new Response(new ReadableStream({
      start(controller) { controller.enqueue(new TextEncoder().encode('{"partial":')) }
    }), { headers: { 'X-Test': 'retained' } })
  })
  await assert.rejects(request('/slow', { timeoutMs: 15 }), { name: 'TimeoutError' })
  assert.ok(signal.aborted)
  const control = new AbortController()
  const raw = await requestRaw('/stream', { signal: control.signal })
  assert.equal(raw.headers.get('X-Test'), 'retained')
  const reader = raw.body.getReader()
  assert.equal(new TextDecoder().decode((await reader.read()).value), '{"partial":')
  const pending = reader.read()
  control.abort()
  await assert.rejects(pending, { name: 'AbortError' })
  assert.ok(signal.aborted)
  await assert.rejects(request('/store', { method: 'POST', timeoutMs: 15 }), { code: 'request_outcome_unknown' })
})

test('truncated write JSON and interrupted downloads are uncertain, without retrying commands', async () => {
  let writes = 0
  const { request, requestRaw } = transport(async () => {
    if (++writes === 1) return new Response('{')
    return new Response(new ReadableStream({ pull(controller) { controller.error(new Error('broken')) } }))
  })
  await assert.rejects(request('/store', { method: 'POST' }), { code: 'request_outcome_unknown' })
  const response = await requestRaw('/export', { method: 'POST' })
  await assert.rejects(response.blob(), { code: 'request_outcome_unknown' })
  assert.equal(writes, 2)
})

test('a fully read or cancelled body detaches its original signal and deadline', async () => {
  const signals = []
  const { request, requestRaw } = transport(async (_url, init) => {
    signals.push(init.signal)
    return new Response('{"value":12}')
  })
  const caller = new AbortController()
  const options = { timeoutMs: 20, signal: caller.signal }
  assert.equal((await request('/ok', options)).value, 12)
  await (await requestRaw('/abandon', options)).body.cancel()
  caller.abort()
  await new Promise(resolve => setTimeout(resolve, 30))
  assert.deepEqual(signals.map(signal => signal.aborted), [false, false])
})

test('validation responses keep their field paths and details', async () => {
  const envelopes = [
    { errors: [{ field: 'analysis.wait_time_ms', code: 'less_than_equal' }] },
    { details: { field: 'port' } },
    { field_errors: ['lines.1.wavelength_nm'], details: { validation_errors: [
      { field: 'lines.1.wavelength_nm', code: 'line_wavelength_duplicate', message: '附近已有谱线' },
    ] } },
  ]
  const { requestRaw } = transport(async () => ({
    ok: false, status: 422, text: async () => JSON.stringify({ detail: { message: '需要修正', ...envelopes.shift() } }),
  }), { desktop: false })
  const check = (field, code, message) => assert.rejects(requestRaw('/form', { method: 'POST' }), error => {
    assert.equal(error.message, '需要修正')
    assert.equal(error.fieldIssues.length, 1)
    assert.equal(error.fieldIssues[0].field, field)
    assert.equal(error.fieldIssues[0].code, code)
    assert.equal(error.fieldIssues[0].message, message)
    return true
  })
  await check('analysis.wait_time_ms', 'less_than_equal')
  await check('port')
  await check('lines.1.wavelength_nm', 'line_wavelength_duplicate', '附近已有谱线')
})

test('backend replacement binds new requests to fresh credentials and waits for readiness before writes', async () => {
  let current = { api_base: 'http://127.0.0.1:8010', process_key: 'old', generation: 'old', status: 'running' }
  const sent = []
  const { ensureBackendReady, requestRaw, retireDesktopSession } = transport(async (url, { headers }) => {
    sent.push([url, headers['X-GeoSpectrum-Process-Key']])
    return { ok: true }
  }, { runtime: async () => current })
  await ensureBackendReady()
  current = { api_base: 'http://127.0.0.1:8011', process_key: 'new', generation: 'new', status: 'recovering' }
  retireDesktopSession('retired-session')
  await assert.rejects(requestRaw('/step', { method: 'POST' }), { code: 'backend_starting' })
  current.status = 'running'
  await ensureBackendReady()
  await assert.rejects(requestRaw('/step', { method: 'POST', headers: { Authorization: 'Bearer retired-session' } }),
    { code: 'backend_session_retired' })
  await requestRaw('/read')
  assert.deepEqual(sent, [
    ['http://127.0.0.1:8010/health', 'old'],
    ['http://127.0.0.1:8011/health', 'new'],
    ['http://127.0.0.1:8011/read', 'new']
  ])
})

test('the desktop handshake is cached until the native generation changes', async () => {
  const source = readFileSync(new URL('../frontend/src/platform/runtime.ts', import.meta.url), 'utf8')
  const module = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 }
  }).outputText
  const exports = {}
  let dispatch
  let calls = 0
  let current = { process_key: 'old', status: 'running' }
  vm.runInNewContext(module, {
    exports,
    window: { __TAURI__: {
      core: { invoke: async () => { calls++; return current } },
      event: { listen: async (_event, handler) => { dispatch = handler } }
    } }
  })
  assert.equal((await exports.desktopRuntime()).process_key, 'old')
  assert.equal((await exports.desktopRuntime()).process_key, 'old')
  assert.equal(calls, 1)
  current = { status: 'blocked' }
  dispatch()
  await assert.rejects(exports.desktopRuntime(), { message: /本地服务已中断/ })
  current = { process_key: 'new', status: 'running' }
  dispatch()
  assert.equal((await exports.desktopRuntime()).process_key, 'new')
  assert.equal((await exports.desktopRuntime()).process_key, 'new')
  assert.equal(calls, 3)
})

test('desktop startup callers share one probe and retry while sidecar starts', async () => {
  let calls = 0
  const { ensureBackendReady } = transport(async (url) => {
    assert.equal(url, 'http://localhost/health')
    if (++calls === 1) throw new TypeError('not ready')
    return { ok: true }
  })
  await Promise.all([ensureBackendReady(), ensureBackendReady()])
  assert.equal(calls, 2)
  await ensureBackendReady()
  assert.equal(calls, 2)
})

test('cancellation stops retries and an already cancelled command is never sent', async () => {
  const controller = new AbortController()
  const sent = []
  const { ensureBackendReady, requestRaw } = transport(async (_url, { signal }) => {
    sent.push(signal)
    throw new TypeError('offline')
  }, {
    onTimer: ms => {
      if (ms === 100) queueMicrotask(() => controller.abort())
    }
  })
  await assert.rejects(ensureBackendReady(controller.signal), { name: 'AbortError' })
  await assert.rejects(requestRaw('/create', { method: 'POST', signal: controller.signal }), { name: 'AbortError' })
  assert.equal(sent.length, 1)
  assert.equal(sent[0].aborted, true)
})

test('cancelling one startup caller leaves the shared probe running for the other', async () => {
  const controller = new AbortController()
  let calls = 0
  const { ensureBackendReady } = transport(async (_url, { signal }) => {
    if (++calls === 1) {
      controller.abort()
      throw new TypeError('not ready')
    }
    assert.equal(signal.aborted, false)
    return { ok: true }
  })
  const cancelled = ensureBackendReady(controller.signal)
  const waiting = ensureBackendReady()
  await assert.rejects(cancelled, { name: 'AbortError' })
  await waiting
  assert.equal(calls, 2)
})

test('desktop reads fail once on network loss and only explicit reconnection restarts the wait', async () => {
  let online = false
  const sent = [], timers = []
  const { ensureBackendReady, requestRaw, resetBackendReady } = transport(async (url, { method = 'GET' }) => {
    sent.push([url, method])
    if (!online) throw new TypeError('offline')
    return { ok: true }
  }, {
    onTimer: ms => {
      timers.push(ms)
      if (ms === 100) online = true
    }
  })
  await assert.rejects(requestRaw('/data'), { message: 'offline' })
  assert.deepEqual(timers, [8000])
  await ensureBackendReady()
  online = false
  sent.length = 0
  timers.length = 0
  await assert.rejects(requestRaw('/data'), { message: 'offline' })
  await assert.rejects(requestRaw('/health', { method: 'HEAD' }), { message: 'offline' })
  await ensureBackendReady()
  assert.deepEqual(sent, [['http://localhost/data', 'GET'], ['http://localhost/health', 'HEAD']])
  assert.deepEqual(timers, [8000, 8000])

  resetBackendReady()
  await ensureBackendReady()
  assert.deepEqual(sent.slice(2), [['http://localhost/health', 'GET'], ['http://localhost/health', 'GET']])
  assert.deepEqual(timers.slice(2), [25000, 100])
})

test('initial reads retry transient failures and propagate a rejected session without retrying', async () => {
  const { ApiError, retryInitialRead } = transport(async () => { throw new Error('unused') })
  const signal = new AbortController().signal
  let attempts = 0
  const value = await retryInitialRead(async () => {
    if (++attempts === 1) throw new ApiError('starting', 503)
    return 'ready'
  }, signal)
  assert.equal(value, 'ready')
  assert.equal(attempts, 2)

  attempts = 0
  await assert.rejects(retryInitialRead(async () => {
    attempts++
    throw new ApiError('session expired', 401)
  }, signal), { status: 401 })
  assert.equal(attempts, 1)
})

test('capture list retries only a timed-out GET once and cancels superseded reads', async () => {
  const calls = []
  const timers = []
  const controller = new AbortController()
  let fault = 'timeout'
  const client = transport(async (url, { signal, method = 'GET' }) => {
    assert.equal(method, 'GET')
    const { pathname, search } = new URL(url)
    calls.push(pathname + search)
    const hang = () => new Promise((_, reject) => signal.addEventListener('abort', () => reject(signal.reason), { once: true }))
    if (pathname.endsWith('/options')) {
      if (fault === 'options' && calls.length === 1) return hang()
      return { ok: true, json: async () => ({ queues: [] }) }
    }
    if (fault === 'denied') return { ok: false, status: 403, text: async () => 'forbidden' }
    if (fault === 'options' || (fault === 'timeout' && calls.length === 3)) return { ok: true, json: async () => [{ id: 26 }] }
    if (fault === 'cancelled') queueMicrotask(() => controller.abort())
    return hang()
  }, { timeout: true, onTimer: ms => timers.push(ms) })
  function loadModule(file, deps) {
    const source = readFileSync(new URL(`../frontend/src/${file}`, import.meta.url), 'utf8')
    const code = ts.transpileModule(source, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 }
    }).outputText
    const exports = {}
    vm.runInNewContext(code, { exports, require: name => deps[name], DOMException, URLSearchParams })
    return exports
  }
  const { acquisitionApi } = loadModule('api/acquisition.ts', { './client': client, './devices': {} })
  const { loadAcquisitionList, acquisitionHistory } = loadModule('pages/acquisition/acquisitionHistory.ts', { '../../api': { api: acquisitionApi } })
  const load = () => loadAcquisitionList('session', 'sample', 50, 'ES', controller.signal)
  const [, result] = await load()
  assert.equal(result.tasks[0].id, 26)
  const base = '/api/v1/acquisitions/tasks?task_kind=sample&include_discarded=false&limit='
  const tasks = base + '51&offset=50&search=ES&group_by_queue=true'
  const options = '/api/v1/acquisitions/options'
  assert.deepEqual(calls, [options, tasks, tasks])
  assert.deepEqual(timers, [8000, 8000, 8000])
  calls.length = 0
  fault = 'options'
  assert.equal((await load())[1].tasks[0].id, 26)
  assert.deepEqual(calls, [options, tasks, options])
  await acquisitionHistory('session', 'sample', 0, '', { queue: { id: 8 } })
  await acquisitionHistory('session', 'sample', 0, '', { sampleSessionId: 'batch26' })
  assert.deepEqual(calls.slice(-2), [base + '51&offset=0&queue_id=8', base + '200&offset=0&sample_session_id=batch26'])
  calls.length = 0
  fault = 'persistent'
  await assert.rejects(load(), { name: 'TimeoutError' })
  assert.deepEqual(calls, [options, tasks, tasks])
  calls.length = 0
  fault = 'denied'
  await assert.rejects(load(), { status: 403 })
  assert.deepEqual(calls, [options, tasks])
  calls.length = 0
  fault = 'cancelled'
  await assert.rejects(load(), { name: 'AbortError' })
  assert.deepEqual(calls, [options, tasks])
})

test('a desktop HTTP error establishes connectivity and browser startup does not probe', async () => {
  let calls = 0
  const desktop = transport(async () => {
    calls++
    return { ok: false, status: 401, text: async () => '{"detail":"unauthorized"}' }
  })
  await assert.rejects(desktop.requestRaw('/auth/me'), { status: 401 })
  await desktop.ensureBackendReady()
  const browser = transport(async () => { calls++ }, { desktop: false })
  await browser.ensureBackendReady()
  assert.equal(calls, 1)
})

test('a hanging command times out without being resubmitted', async () => {
  let calls = 0
  const { requestRaw } = transport(
    (_url, { signal }) =>
      new Promise((_resolve, reject) => {
        calls++
        signal.addEventListener('abort', () => reject(signal.reason), { once: true })
      }),
    { timeout: true }
  )
  await assert.rejects(requestRaw('/step', { method: 'POST' }), { code: 'request_outcome_unknown' })
  assert.equal(calls, 1)
})


test('Windows printing can wait for its dialog without retrying or leaking transport options', async () => {
  const timers = [], sent = []
  const { requestRaw } = transport(async (_url, init) => { sent.push(init); return { ok: true } },
    { onTimer: value => timers.push(value) })
  await requestRaw('/print', { method: 'POST', timeoutMs: 300000 })
  await requestRaw('/health')
  assert.deepEqual(timers, [300000, 8000])
  assert.equal(sent.length, 2)
  assert.ok(sent.every(init => !Object.hasOwn(init, 'timeoutMs')))
})
