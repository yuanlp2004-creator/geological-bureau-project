/**
 * After npm run build in app/frontend, run node ../tests/style_cascade_workflow.mjs [base SHA] [dist].
 * Requires the Git base (default f867181), Edge, Python with app dependencies, and Playwright.
 * Override GEOSPECTRUM_PYTHON, PLAYWRIGHT_CHANNEL or PLAYWRIGHT_MODULE_PATH as needed.
 * Set STYLE_OUTPUT to a temporary directory to retain both PNGs of each pair.
 * Compare both sheets on the same DOM. Live clocks, transient notices, or changing capture frames can
 * change pixels between screenshots, so use an idle fixture. No pixel differences are ignored.
 */
import assert from 'node:assert/strict'
import { execFileSync, spawn } from 'node:child_process'
import { createRequire } from 'node:module'
import { access, copyFile, mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { createServer } from 'node:net'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { call, navigate, setWorkspaceTheme } from './contract_browser_support.mjs'
import { waitForSpectrumInk } from './legacy_desk_test_support.mjs'

const app = fileURLToPath(new URL('../', import.meta.url))
const frontend = path.join(app, 'frontend')
const require = createRequire(path.join(frontend, 'package.json'))
const { chromium } = require(process.env.PLAYWRIGHT_MODULE_PATH || 'playwright')
const { build, preview } = await import(pathToFileURL(require.resolve('vite')).href)
const base = process.argv[2] || 'f867181'
assert.match(base, /^[a-f0-9]{7,40}$/i)
const dist = path.resolve(process.argv[3] || path.join(frontend, 'dist'))
const output = process.env.STYLE_OUTPUT && path.resolve(process.env.STYLE_OUTPUT)
await access(path.join(dist, 'index.html'))
if (output) await mkdir(output, { recursive: true })

// Resolve the previous styles against the current JS. Never restore files in the worktree.
async function baselineCss() {
  const imported = new Set()
  const result = await build({
    root: frontend, configLoader: 'runner', logLevel: 'error',
    build: { write: false, reportCompressedSize: false },
    plugins: [{
      name: 'prior-styles', enforce: 'pre',
      load(id) {
        const file = path.relative(frontend, id).split(path.sep).join('/')
        if (!file.startsWith('src/') || !file.endsWith('.css')) return
        imported.add(file)
        return execFileSync('git', ['show', base + ':app/frontend/' + file], { cwd: app, encoding: 'utf8' })
      },
    }],
  })
  assert.ok(imported.has('src/styles/global.css') && imported.has('src/styles/visual-refinement.css'))
  const css = result.output.filter(item => item.fileName.endsWith('.css'))
  assert.equal(css.length, 1, 'Check stylesheet ordering separately if code splitting changes')
  return css[0].source
}

async function freePort() {
  const server = createServer()
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  const port = server.address().port
  await new Promise(resolve => server.close(resolve))
  return port
}

async function seed(page, data) {
  const username = 'style-admin', password = 'style-test-password'
  await page.getByRole('heading', { name: '初始化本地管理员' }).waitFor()
  await page.getByLabel('用户名', { exact: true }).fill(username)
  await page.getByLabel('密码', { exact: true }).fill(password)
  await page.getByLabel('确认密码', { exact: true }).fill(password)
  await page.getByRole('button', { name: '创建管理员' }).click()
  await page.getByRole('heading', { name: '登录工作台' }).waitFor()
  await page.getByLabel('用户名', { exact: true }).fill(username)
  await page.getByLabel('密码', { exact: true }).fill(password)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await page.getByTestId('workspace').waitFor()
  const method = await call(page, '/api/v1/methods', { name: '样式回归' })
  const line = JSON.parse(await readFile(new URL('fixtures/station17-line.json', import.meta.url), 'utf8'))
  const prefix = '/api/v1/methods/' + method.id
  await call(page, prefix + '/lines', line)
  await call(page, prefix + '/publish', {})
  await call(page, prefix + '/open', {})
  const sample = path.join(data, 'sample.cdt')
  await copyFile(path.join(app, '../Spec Source/Bin/DATA/测试15-5_20170509_[2-16].cdt'), sample)
  const source = await call(page, '/api/v1/legacy-migration/open-file', { purpose: 'spectra', path: sample })
  await page.reload()
  await page.getByTestId('workspace').waitFor()
  return 'raw:' + source.record_ids[0]
}

async function checkPageLoadRecovery(page) {
  const module = /\/assets\/MethodsPage-[^/]+\.js$/
  const opened = await page.evaluate(() => performance.getEntriesByType('resource').map(item => item.name))
  assert.equal(opened.some(url => module.test(url)), false, 'methods must not load at startup')
  let requests = 0
  const intercept = route => ++requests === 1 ? route.abort('failed') : route.continue()
  await page.route(module, intercept)
  await navigate(page, 'methods', '方法管理与参数', '.error-panel[role="alert"]')
  const panel = page.getByRole('alert').filter({ hasText: '页面加载失败' })
  assert.equal(requests, 1)
  const start = await page.evaluate(() => performance.timeOrigin)
  await panel.getByRole('button', { name: '重试' }).click()
  await page.locator('.methods-page').waitFor({ timeout: 10000 })
  assert.equal(await page.evaluate(() => performance.timeOrigin), start, 'retry must not reload the app')
  assert.equal(requests, 2)
  await page.unroute(module, intercept)
}

async function checkOrder(page, baseline) {
  return page.evaluate(css => {
    const actual = document.querySelectorAll('link[rel="stylesheet"]')
    if (actual.length !== 1) throw Error('Expected one production stylesheet')
    const prior = document.createElement('style')
    prior.id = 'baseline'
    prior.textContent = css
    actual[0].before(prior)
    const anchors = ['.app-shell', '.status-dot', '.page-content', '.message-row', '.auth-panel',
      '.navigation-panel', '.report-builder', '.spectrum-viewer-layout', ':root .app-shell .refined-page',
      ':root .app-shell .workspace-page .workspace-grid', ':root .app-shell .methods-page .spectral-workbench',
      ':root .app-shell .spectrum-viewer-page .spectrum-viewer-layout', '.app-shell .maintenance-basic']
    const order = [prior, actual[0]].map(element => {
      const rules = [...element.sheet.cssRules]
      let last = -1
      for (const anchor of anchors) {
        const index = rules.findIndex(rule => rule.selectorText?.split(', ').includes(anchor))
        if (index <= last) throw Error('Missing or reordered style rule: ' + anchor)
        last = index
      }
      return rules.length
    })
    prior.sheet.disabled = true
    return order
  }, baseline)
}

async function capture(page, key, before) {
  await page.evaluate(async before => {
    // Force the full page to repaint in each pass. A partial repaint after switching
    // sheets can otherwise reuse different antialiased tiles around rounded controls.
    const root = document.documentElement
    const visibility = root.style.visibility
    root.style.visibility = 'hidden'
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
    document.querySelector('#baseline').sheet.disabled = !before
    document.querySelector('link[rel="stylesheet"]').sheet.disabled = before
    document.activeElement?.blur()
    root.style.visibility = visibility
  }, before)
  await page.evaluate(() => document.fonts.ready)
  await delay(300)
  const metrics = await page.evaluate(() => [...document.querySelectorAll('.app-shell, .app-shell *')].map(el => {
    const s = getComputedStyle(el), r = el.getBoundingClientRect()
    return [el.tagName, el.getAttribute('class'), r.x, r.y, r.width, r.height, s.display, s.color, s.backgroundColor,
      s.borderColor, s.borderWidth, s.fontFamily, s.fontSize, s.lineHeight, s.margin, s.padding, s.gap, s.overflow,
      s.gridTemplateColumns, s.flex, s.minWidth, s.maxWidth]
  }))
  assert.ok(metrics.length, 'Application shell lost while capturing ' + key)
  const png = await page.screenshot({ animations: 'disabled', caret: 'hide' })
  if (output) await writeFile(path.join(output, key + (before ? '-before.png' : '-after.png')), png)
  return { metrics, png }
}

const baseline = await baselineCss()
const data = await mkdtemp(path.join(tmpdir(), 'geospectrum-style-'))
let browser, server, backend, backendError
try {
  const backendPort = await freePort()
  process.env.VITE_API_TARGET = 'http://127.0.0.1:' + backendPort
  backend = spawn(process.env.GEOSPECTRUM_PYTHON || 'python',
    ['-B', '-m', 'uvicorn', 'backend.main:app', '--host', '127.0.0.1', '--port', String(backendPort), '--no-access-log'],
    { cwd: app, env: { ...process.env, SPECTRUM_DATA_DIR: data }, windowsHide: true, stdio: 'inherit' })
  backend.on('error', error => { backendError = error })
  for (let i = 0; i < 150; i++) {
    const ready = (await fetch(process.env.VITE_API_TARGET + '/health').catch(() => null))?.ok
    if (backendError) throw backendError
    if (ready) break
    if (backend.exitCode !== null || i === 149) throw Error('Isolated API failed to start')
    await delay(100)
  }
  const port = await freePort()
  server = await preview({ root: frontend, configLoader: 'runner', build: { outDir: dist },
    preview: { host: '127.0.0.1', port, strictPort: true } })
  browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge', headless: true })
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
  const errors = []
  page.on('pageerror', e => errors.push(e.message))
  await page.goto('http://127.0.0.1:' + port)
  const id = await seed(page, data)
  const rules = await checkOrder(page, baseline)
  const cases = []
  await page.addLocatorHandler(page.getByRole('dialog', { name: '谱文件与当前方法不符' }), dialog =>
    dialog.getByRole('button', { name: '继续查看' }).click())
  for (const [name, group, label, selector] of [
    ['workspace'], ['methods', 'methods', '方法管理与参数', '.methods-page'],
    ['sample', 'analysis-tests', '样品摄谱', '[data-testid="sample-acquisition-page"]'],
    ['spectra', 'analysis-tests', '谱图查看', '[data-testid="spectrum-viewer-page"]'],
  ]) {
    if (name === 'methods') await checkPageLoadRecovery(page)
    else if (group) await navigate(page, group, label, selector)
    if (name === 'spectra') await waitForSpectrumInk(page.getByTestId('spectrum-viewer-page'), { id })
    await delay(600)
    for (const theme of ['light', 'dark']) {
      await setWorkspaceTheme(page, theme)
      for (const [width, height] of [[1060, 680], [1440, 900], [1920, 1080]]) {
        const key = [name, theme, width].join('-')
        await page.setViewportSize({ width, height })
        await page.mouse.move(0, 0)
        // Finish resize-driven layout and canvas redraw before changing the active sheet.
        await delay(350)
        const a = await capture(page, key, true)
        const b = await capture(page, key, false)
        const different = a.metrics.findIndex((el, i) => JSON.stringify(el) !== JSON.stringify(b.metrics[i]))
        cases.push({ key, elements: a.metrics.length, sameStyle: different < 0 && a.metrics.length === b.metrics.length,
          samePixels: a.png.equals(b.png) })
        if (different >= 0) console.error(key, a.metrics[different], b.metrics[different])
      }
    }
  }
  console.log(JSON.stringify({ base, rules, cases, errors }, null, 2))
  assert.deepEqual(errors, [])
  assert.ok(cases.every(c => c.sameStyle && c.samePixels), 'Style or pixel mismatch. Set STYLE_OUTPUT to inspect both captures.')
} finally {
  await browser?.close()
  await server?.close()
  if (backend?.pid && backend.exitCode === null && backend.signalCode === null) {
    const closed = new Promise(resolve => backend.once('exit', resolve))
    backend.kill()
    await closed
  }
  await rm(data, { recursive: true, force: true, maxRetries: 5 })
}
