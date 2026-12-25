import assert from 'node:assert/strict'
import { spawn, spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { createServer } from 'node:net'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { call, navigate } from '../../../../../../app/tests/contract_browser_support.mjs'

const project = fileURLToPath(new URL('../../../../../../', import.meta.url))
const here = path.dirname(fileURLToPath(import.meta.url))
const app = path.join(project, 'app')
const old = path.join(here, '../../2026-12-03-seven-same-file/legacy')
const mtd = process.argv[2] ? path.resolve(process.argv[2]) : path.join(project, 'Spec Source/Bin/DIRECT.MTD')
const historical = path.join(project, 'Spec Source/Bin/DATA/测试15-5_20170509_[2-16].cmt')
const short = path.join(old, '采集文件/测试15-5_20261203_0425.cmt')
const output = process.argv[3] ? path.resolve(process.argv[3]) : null
const python = process.env.GEOSPECTRUM_PYTHON || 'python'
const require = createRequire(path.join(app, 'package.json'))
const { chromium } = require(process.env.PLAYWRIGHT_MODULE_PATH || 'playwright')
const digest = async file => createHash('sha256').update(await readFile(file)).digest('hex')
const before = await Promise.all([mtd, historical, short].map(digest))
assert.deepEqual(before, [
  '6bc3f5fb1bf483078c4fac00406d27f91f66ffae2d7ddac666ffea2b8c022dc0',
  'db09294199d9f49ee2dfb7e17e9dd58f35048b742c06cea2caf93f4f1329f3aa',
  'bf777efe6ef9742c0c1aefa71fef9575a182e459ed650edaa6339dab29f16add'
])

async function availablePort() {
  const server = createServer()
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  const { port } = server.address()
  await new Promise(resolve => server.close(resolve))
  return port
}

async function waitUntilReady(url, process) {
  for (let attempt = 0; attempt < 150; attempt++) {
    assert.equal(process.exitCode, null, `Service stopped at ${url}`)
    try {
      if ((await fetch(url)).ok) return
    } catch {}
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  throw new Error(`Service unavailable at ${url}`)
}

const scratch = await mkdtemp(path.join(tmpdir(), 'geospectrum-legacy-full-time-'))
const children = []
let browser
try {
  const backendPort = await availablePort()
  const frontendPort = await availablePort()
  const root = `http://127.0.0.1:${frontendPort}`
  const backend = `http://127.0.0.1:${backendPort}`
  children.push(spawn(python, ['-m', 'uvicorn', 'backend.main:app', '--host', '127.0.0.1', '--port', String(backendPort)],
    { cwd: app, env: { ...process.env, SPECTRUM_DATA_DIR: scratch }, stdio: ['ignore', 'ignore', 'inherit'], windowsHide: true }))
  await waitUntilReady(`${backend}/health`, children.at(-1))
  const frontend = path.join(app, 'frontend')
  children.push(spawn(process.execPath, [path.join(frontend, 'node_modules/vite/bin/vite.js'), '--configLoader', 'runner',
    '--host', '127.0.0.1', '--port', String(frontendPort), '--strictPort'],
    { cwd: frontend, env: { ...process.env, VITE_API_TARGET: backend }, stdio: ['ignore', 'ignore', 'inherit'], windowsHide: true }))
  await waitUntilReady(root, children.at(-1))
  browser = await chromium.launch({ channel: 'msedge', headless: true })
  const page = await browser.newPage({ acceptDownloads: true })
  await page.goto(root)
  const username = 'full-time-qa'
  const password = 'full-time-review-password'
  await page.getByLabel('用户名', { exact: true }).fill(username)
  await page.getByLabel('密码', { exact: true }).fill(password)
  await page.getByLabel('确认密码', { exact: true }).fill(password)
  await page.getByRole('button', { name: '创建管理员', exact: true }).click()
  await page.getByRole('heading', { name: '登录工作台' }).waitFor()
  await page.getByLabel('用户名', { exact: true }).fill(username)
  await page.getByLabel('密码', { exact: true }).fill(password)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await page.getByTestId('workspace').waitFor()
  const imported = await call(page, '/api/v1/legacy-migration/open-file', { purpose: 'methods', path: mtd })
  assert.equal(imported.source_sha256, before[0])
  const methods = await call(page, '/api/v1/methods')
  const method = methods.find(item => item.name === '测试15-5')
  assert.ok(method)
  await call(page, '/api/v1/methods/current', { method_id: method.id })
  await navigate(page, 'data', '打印与导出', '[data-testid="data-processing-page"]')
  await page.getByRole('tab', { name: '全时数据', exact: true }).click()
  const panel = page.getByRole('tabpanel', { name: '全时数据', exact: true })

  async function openCmt(file, sha) {
    await panel.getByRole('button', { name: '打开 CMT', exact: true }).click()
    await panel.getByLabel('打开 CMT路径', { exact: true }).fill(file)
    const reply = page.waitForResponse(response => response.url().endsWith('/api/v1/legacy-migration/open-file'), { timeout: 120000 })
    await panel.getByRole('button', { name: '打开并保存', exact: true }).click()
    const response = await reply
    assert.equal(response.status(), 200, await response.text())
    assert.equal((await response.json()).source_sha256, sha)
    await panel.getByText('1 个文件已打开并保存', { exact: true }).waitFor()
  }

  async function download(fileName) {
    const pending = page.waitForEvent('download', { timeout: 120000 })
    await panel.getByRole('button', { name: '导出 Excel', exact: true }).click()
    const download = await pending
    assert.match(download.suggestedFilename(), /-全时数据\.xlsx$/)
    await download.saveAs(path.join(scratch, fileName))
  }

  await openCmt(historical, before[1])
  await download('historical.xlsx')
  await openCmt(short, before[2])
  await download('short.xlsx')
  await panel.getByLabel('全时起始帧').fill('2')
  await panel.getByLabel('全时结束帧').fill('3')
  await download('short-2-3.xlsx')
  assert.deepEqual(await Promise.all([mtd, historical, short].map(digest)), before)

  const verification = spawnSync(python, ['-X', 'utf8', path.join(here, 'verify.py'), scratch],
    { cwd: app, encoding: 'utf8', windowsHide: true })
  assert.equal(verification.status, 0, verification.stderr)
  const report = { input_sources_unchanged: true, mtd_sha256: before[0], ...JSON.parse(verification.stdout) }
  const evidence = JSON.stringify(report, null, 2) + '\n'
  if (output) await writeFile(output, evidence)
  process.stdout.write(evidence)
} finally {
  await browser?.close()
  await Promise.all(children.map(child => new Promise(resolve => {
    if (child.exitCode !== null) return resolve()
    child.once('exit', resolve)
    child.kill()
  })))
  await rm(scratch, { force: true, recursive: true })
}
