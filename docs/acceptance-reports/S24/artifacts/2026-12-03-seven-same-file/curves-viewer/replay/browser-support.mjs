import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { spawn } from 'node:child_process'
import { createServer } from 'node:net'
import { copyFile, mkdtemp, mkdir, readFile, rm, writeFile } from 'node:fs/promises'
import { createWriteStream } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { createHash } from 'node:crypto'

const scriptDirectory = path.dirname(fileURLToPath(import.meta.url))
const repo = path.resolve(scriptDirectory, '../../../../../../..')
const app = path.join(repo, 'app')
const require = createRequire(path.join(app, 'package.json'))
const sourceDir = path.join(repo, 'Spec Source/Bin/DATA')
const { chromium } = require(process.env.PLAYWRIGHT_MODULE_PATH || 'playwright')
const fromTests = file => import(pathToFileURL(path.join(app, 'tests', file)).href)
const { call, navigate } = await fromTests('contract_browser_support.mjs')
const { waitForSpectrumInk, openViewerPlotMenu, openViewerPlotAction, setViewerDisplayMode } =
  await fromTests('legacy_desk_test_support.mjs')
const python = process.env.GEOSPECTRUM_PYTHON || 'python'
const sha = buffer => createHash('sha256').update(buffer).digest('hex').toUpperCase()
async function freePort() {
  const server = createServer()
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
  const port = server.address().port
  await new Promise((resolve) => server.close(resolve))
  return port
}

async function ready(url, child) {
  for (let attempt = 0; attempt < 150; attempt++) {
    if (child.launchError) throw child.launchError
    if (child.exitCode !== null) throw new Error(`Test server exited: ${url}`)
    try {
      if ((await fetch(url)).ok) return
    } catch {}
    await new Promise((resolve) => setTimeout(resolve, 100))
  }
  throw new Error(`Test server timed out: ${url}`)
}

async function logIn(page, username, password) {
  await page.getByRole('heading', { name: '登录工作台' }).waitFor()
  await page.getByLabel('用户名', { exact: true }).fill(username)
  await page.getByLabel('密码', { exact: true }).fill(password)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await page.waitForFunction(() => !!sessionStorage.getItem('geospectrum.token') && !document.querySelector('.auth-form'))
}

function compact(value) {
  if (!value || typeof value !== 'object') return value
  if (Array.isArray(value)) return value.length > 12 ? { count: value.length, first: compact(value[0]), last: compact(value.at(-1)) } : value.map(compact)
  return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, compact(item)]))
}
function button(scope, name) { return scope.getByRole('button', { name, exact: true }) }
function label(scope, name) { return scope.getByLabel(name, { exact: true }) }

async function openFile(page, scope, name, fullPath) {
  await button(scope, name).click()
  await label(scope, name + '路径').fill(fullPath)
  const pending = page.waitForResponse(r => r.url().endsWith('/legacy-migration/open-file') && r.request().method() === 'POST', { timeout: 180000 })
  await button(scope, '打开并保存').click()
  const response = await pending
  assert.ok(response.ok(), await response.text())
  return response.json()
}
async function canvas(scope) {
  return scope.locator('canvas.spectrum-canvas').first().evaluate(node => ({ ...node.dataset,
    bitmap: node.toDataURL(),
    viewTitle: node.parentElement.querySelector('svg')?.getAttribute('aria-label') }))
    .then(({bitmap, ...details}) => ({ ...details, bitmapHash: sha(bitmap) }))
}
async function namedMenu(menu) {
  return menu.locator('[role=menuitem], [role=menuitemcheckbox]').evaluateAll(items =>
    items.map(item => ({ text: item.textContent.trim(), disabled: item.getAttribute('aria-disabled'), checked: item.getAttribute('aria-checked') })))
}
async function activeData(scope) {
  return scope.evaluate(e => ({
    stage: e.dataset.stage, source: e.dataset.sourceSha, rows: e.querySelectorAll('.spectrum-record-row, .dispersion-task-list button').length,
    selected: [...e.querySelectorAll('[aria-selected=true], .dispersion-task-list button[aria-current=true]')].slice(0,4).map(el=>el.innerText),
    options: Array.from(e.querySelector('select[aria-label="选择CCD"]')?.options || [], o => [o.value,o.text]),
    ccd: e.querySelector('select[aria-label="选择CCD"]')?.value ?? null,
    coordinates: e.querySelector('[aria-label="谱图同步读数"]')?.textContent,
    exposure: e.querySelector('[aria-label="曝光区间"]')?.value ?? null,
    plotKinds: [...e.querySelectorAll('button[aria-label]')].filter(el => el.querySelector('[data-spectroscopy-icon]')).map(el => [el.getAttribute('aria-label'),el.disabled]),
    title: e.querySelector('.legacy-window-caption')?.textContent,
  }))
}
async function exposure(page, scope, start, end) {
  const input = label(scope,'曝光区间')
  await input.fill(start + '-' + end)
  await input.press('Enter')
  await input.blur()
  await waitForSpectrumInk(scope)
  return await canvas(scope)
}
async function placePointer(page, scope, fractionX, fractionY=.40) {
  const rect = await scope.locator('svg.spectrum-plot .plot-background').first().boundingBox()
  assert.ok(rect)
  await page.mouse.move(rect.x+rect.width*fractionX, rect.y+rect.height*fractionY)
  return { x: rect.x+rect.width*fractionX, y: rect.y+rect.height*fractionY }
}
async function samplePoint(page, scope, point) {
  const coord = label(scope, '定位谱线')
  await coord.fill(point)
  await coord.press('Enter')
  await coord.blur()
  await waitForSpectrumInk(scope)
}

async function seedMethod(page, data) {
  const original = path.resolve(app,'../Spec Source/Bin/DIRECT.MTD')
  const staged = path.join(data, 'DIRECT.MTD')
  const source = process.env.GEOSPECTRUM_REPLAY_MTD || original
  await copyFile(source, staged)
  assert.equal(sha(await readFile(staged)), '6BC3F5FB1BF483078C4FAC00406D27F91F66FFAE2D7DDAC666FFEA2B8C022DC0')
  for (const companion of ['DIRECT.CFG','DIRECT.OPT']) await copyFile(path.join(path.dirname(source),companion),path.join(data,companion))
  const result = await call(page, '/api/v1/legacy-migration/open-file', { purpose:'methods', path:staged })
  const methods = (await call(page, '/api/v1/methods')).filter(m=>result.method_ids.includes(m.id))
  const chosen = methods.find(m=>[m.version,m.published_version].some(v=>v?.lines?.some(line=>String(line.id).startsWith('legacy-24-'))))
    ?? methods.find(m=>m.published_version)
  assert.ok(chosen,JSON.stringify(methods.map(m=>[m.name,m.status])))
  await call(page,'/api/v1/methods/'+chosen.id+'/open',{})
  await page.reload()
  await page.getByTestId('workspace').waitFor()
  return {source:path.relative(app,source),sha:sha(await readFile(staged)),selected:chosen.name, methodId:chosen.id,
    candidates:methods.map(m=>({id:m.id,name:m.name,state:m.status,lineFirst:m.version?.lines?.[0]?.id}))}

}

export async function runReplay(report, replay) {
  const evidence = path.resolve(process.env.CURVES_REPLAY_OUTPUT || path.join(app, '.local/test-runs/seven-same-file-curves'))
  const output = path.join(evidence, 'logs', path.basename(report, '.json'))
  await mkdir(output, { recursive: true })
  const data = await mkdtemp(path.join(tmpdir(), 'geospectrum-r4-'))
  const children = []
  const logs = []
  let browser, activePage
  const dataPort = await freePort()
  const uiPort = await freePort()
  const api = 'http://127.0.0.1:' + dataPort
  const url = 'http://127.0.0.1:' + uiPort
  const summary = {
    environment: 'Current checkout React and FastAPI, headless Edge, fresh SQLite, browser path form',
    files: {}, observations: {}, failures: [], console: [],
  }
  function start(command, args, cwd, env, name) {
    const log = createWriteStream(path.join(output, `${name}.log`))
    logs.push(log)
    const child = spawn(command, args, {
      cwd,
      env: { ...process.env, ...env },
      windowsHide: true,
      stdio: ['ignore', 'pipe', 'pipe']
    })
    child.stdout.pipe(log, { end: false })
    child.stderr.pipe(log, { end: false })
    child.on('error', (error) => {
      child.launchError = error
    })
    children.push(child)
    return child
  }

  async function step(name, action) {
    try {
      const value = await action()
      summary.observations[name] = value
      console.log('PASS', name, JSON.stringify(value).slice(0, 180))
      return value
    } catch (error) {
      const note = { name, error: String(error) }
      summary.failures.push(note)
      console.error('FAIL', name, String(error).slice(0, 700))
    }
  }

  try {
    const backend = start(python, ['-m','uvicorn','backend.main:app','--host','127.0.0.1','--port',String(dataPort)], app,
      { SPECTRUM_DATA_DIR:data },'backend')
    await ready(api+'/health',backend)
    const vite = start(process.execPath,[path.join(app,'frontend/node_modules/vite/bin/vite.js'),'--configLoader','runner','--host','127.0.0.1','--port',String(uiPort),'--strictPort'],
      path.join(app,'frontend'), { VITE_API_TARGET:api }, 'vite')
    await ready(url,vite)
    browser = await chromium.launch({ headless:true, channel:'msedge' })
    const page = await browser.newPage({ viewport:{width:1440,height:900}, acceptDownloads:true })
    page.setDefaultTimeout(6500)
    activePage = page
    page.on('pageerror',error=>summary.console.push(String(error)))
    await page.goto(url)
    await page.getByRole('heading', { name: '初始化本地管理员' }).waitFor()
    await label(page,'用户名').fill('curve-review')
    await label(page,'密码').fill('curve-review-local')
    await label(page,'确认密码').fill('curve-review-local')
    await button(page,'创建管理员').click()
    await logIn(page,'curve-review','curve-review-local')
    summary.method = await seedMethod(page, data)
    console.log('METHOD',JSON.stringify(summary.method))
    await replay({ app, data, evidence, page, sourceDir, summary, step, assert, button, label, waitForSpectrumInk, openViewerPlotMenu, openViewerPlotAction, setViewerDisplayMode, call, navigate, openFile, canvas, samplePoint, sha, compact, activeData, exposure, placePointer, namedMenu, output })

  } catch (error) {
    summary.failures.push({ name: 'runner', error: String(error), stack: error.stack })
    console.error(error)
    if (activePage) await activePage.screenshot({ path: path.join(output, 'failure.png') }).catch(() => {})
  } finally {
    await writeFile(path.join(evidence, report), JSON.stringify(summary, null, 2) + '\n')
    await browser?.close()
    for (const child of children) child.kill()
    for (const log of logs) log.end()
    await rm(data, { force: true, recursive: true, maxRetries: 20, retryDelay: 100 })
  }
  if (summary.failures.length || summary.console.length) process.exitCode = 1
}
