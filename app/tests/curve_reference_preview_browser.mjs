import assert from 'node:assert/strict'
import { spawn, spawnSync } from 'node:child_process'
import { once } from 'node:events'
import { mkdir, mkdtemp, rm } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { createServer } from 'node:net'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { setTimeout } from 'node:timers/promises'
import { call, navigate, setWorkspaceTheme } from './contract_browser_support.mjs'

const app = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const require = createRequire(import.meta.url)
const { chromium } = require(process.env.PLAYWRIGHT_MODULE_PATH || 'playwright')
const data = await mkdtemp(path.join(tmpdir(), 'geospectrum-curve-reference-'))
const python = process.env.GEOSPECTRUM_PYTHON || 'python'
const screenshots = process.env.QA_CURVE_REFERENCE_SCREENSHOTS
const children = []
let browser

async function freePort() {
  const server = createServer().listen(0, '127.0.0.1')
  await once(server, 'listening')
  const { port } = server.address()
  await new Promise(resolve => server.close(resolve))
  return port
}

async function start(command, args, cwd, extraEnv, healthUrl) {
  const child = spawn(command, args, {
    cwd, env: { ...process.env, ...extraEnv }, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe']
  })
  children.push(child)
  let log = '', launchError
  child.on('error', error => { launchError = error })
  for (const stream of [child.stdout, child.stderr]) stream.on('data', chunk => { log = (log + chunk).slice(-4000) })
  for (let attempt = 0; attempt < 150; attempt++) {
    if (launchError) throw launchError
    if (child.exitCode != null) break
    try { if ((await fetch(healthUrl)).ok) return } catch {}
    await setTimeout(100)
  }
  throw new Error(`Server unavailable: ${healthUrl}\n${log}`)
}

try {
  const fixture = spawnSync(python, ['-B', 'tests/seed_curve_reference_preview.py', data], {
    cwd: app, encoding: 'utf8', windowsHide: true
  })
  assert.equal(fixture.status, 0, fixture.stderr)
  const { run_id: runId } = JSON.parse(fixture.stdout)
  const backendPort = await freePort()
  const backendUrl = `http://127.0.0.1:${backendPort}`
  await start(python, ['-B', '-m', 'uvicorn', 'backend.main:app', '--host', '127.0.0.1', '--port', String(backendPort)],
    app, { SPECTRUM_DATA_DIR: data }, `${backendUrl}/health`)
  const webPort = await freePort()
  const webUrl = `http://127.0.0.1:${webPort}`
  await start(process.execPath, ['node_modules/vite/bin/vite.js', '--configLoader', 'runner', '--host', '127.0.0.1',
    '--port', String(webPort), '--strictPort'], path.join(app, 'frontend'), { VITE_API_TARGET: backendUrl, CI: 'true' }, webUrl)

  browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge', headless: true })
  const page = await browser.newPage({ viewport: { width: 1060, height: 680 } })
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  await page.goto(webUrl)
  await page.getByLabel('用户名', { exact: true }).fill('curve-reviewer')
  await page.getByLabel('密码', { exact: true }).fill('curve-reference-test')
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await page.getByTestId('workspace').waitFor()
  const workspace = page.locator('.standard-curve-window')
  const endpoint = `/api/v1/analyses/runs/${runId}`
  const actionPath = `${endpoint}/curves/L1/actions`
  const loadCurve = async () => {
    await navigate(page, 'analysis-tests', '样品分析', '.analysis-page')
    const batch = page.getByLabel('选择分析批次')
    await batch.locator(`option[value="${runId}"]`).waitFor({ state: 'attached' })
    if (await batch.inputValue() !== String(runId)) await batch.selectOption(String(runId))
    const plot = page.getByLabel('分析完整谱图')
    await plot.click({ button: 'right', position: { x: 52, y: 80 } })
    const actions = page.getByRole('menuitem', { name: '分析操作', exact: true })
    if (await actions.isVisible()) await actions.click()
    await page.getByRole('menuitem', { name: '曲线与分析结果', exact: true }).click()
    await workspace.waitFor()
  }
  const latestCurve = run => run.curves.lines[0]
  const snapshot = line => line.snapshots.at(-1)
  const sample = (line, name) => line.reference_samples.find(row => row.sample_name === name)
  const openPreview = async () => {
    await workspace.getByRole('tab', { name: '数据预览', exact: true }).click()
    const panel = workspace.getByRole('tabpanel', { name: '数据预览', exact: true })
    await panel.waitFor()
    return panel
  }
  const waitForAction = name => page.waitForResponse(response =>
    new URL(response.url()).pathname === actionPath && response.request().method() === 'POST'
    && response.request().postDataJSON().action === name)

  await loadCurve()
  const line = latestCurve(await call(page, endpoint))
  assert.deepEqual(line.workspace.points.map(point => point.original_intensity), [1, 2, 3, 4])
  assert.equal(line.reference_samples.length, 500)
  assert.equal(await workspace.getByRole('columnheader', { name: '相对误差%' }).count(), 1)
  assert.match(await workspace.getByTestId('standard-curve-kpi-r').innerText(), /^\d\.\d{6}$/)
  assert.doesNotMatch(await workspace.getByTestId('standard-curve-kpi-bar').innerText(), /最大相对误差|有效点数/)

  const preview = await openPreview()
  const search = preview.getByRole('searchbox', { name: '搜索样品号' })
  const apply = preview.getByRole('button', { name: '一键校正', exact: true })
  assert.equal(await preview.locator('tbody tr').count(), 500)
  assert.ok(await apply.isDisabled())
  await search.fill('QA-494')
  assert.equal(await preview.locator('tbody tr').count(), 1)
  assert.ok(await preview.getByRole('checkbox', { name: '选择校正参考 QA-494', exact: true }).isEnabled())
  await search.fill('N1')
  const sameName = preview.getByRole('checkbox', { name: /选择校正参考 N1 · 第 \d+ 组/ })
  assert.equal(await sameName.count(), 2)
  await sameName.nth(1).check()
  assert.equal(await sameName.nth(0).isChecked(), false)
  await sameName.nth(1).uncheck()
  console.log('PASS: 500 reference rows, indexed sample search, same-name identities, and simplified curve metrics')

  await search.fill('S2')
  const standardValue = name => preview.getByRole('textbox', { name: `标准值 ${name}`, exact: true })
  await preview.getByRole('checkbox', { name: '选择校正参考 S2', exact: true }).check()
  await standardValue('S2').fill('-1')
  assert.equal(await standardValue('S2').getAttribute('aria-invalid'), 'true')
  assert.ok(await apply.isDisabled())
  await standardValue('S2').fill('8')
  await search.fill('S3')
  await preview.getByRole('checkbox', { name: '选择校正参考 S3', exact: true }).check()
  await standardValue('S3').fill('11')
  await search.fill('N1')
  const sameNameSamples = line.reference_samples.filter(row => row.sample_name === 'N1')
  const groupLabel = row => `N1 · 第 ${row.sample_group_position + 1} 组`
  const sameNameValues = ['8.6', '9.2']
  for (const [index, row] of sameNameSamples.entries()) {
    await preview.getByRole('checkbox', { name: `选择校正参考 ${groupLabel(row)}`, exact: true }).check()
    await standardValue(groupLabel(row)).fill(sameNameValues[index])
  }
  await preview.getByRole('button', { name: '只看已选（4）', exact: true }).click()
  assert.equal(await preview.locator('tbody tr').count(), 4)
  await workspace.getByRole('tab', { name: '标准列表', exact: true }).click()
  await openPreview()
  assert.equal(await preview.locator('tbody tr').count(), 4)
  for (const theme of ['light', 'dark']) {
    await setWorkspaceTheme(page, theme)
    const layout = await preview.evaluate(node => {
      const bounds = node.getBoundingClientRect()
      const button = node.querySelector('button.primary-button').getBoundingClientRect()
      return { fits: document.documentElement.scrollWidth <= innerWidth + 1,
        controls: button.right <= bounds.right + 1 && button.bottom <= innerHeight,
        table: node.querySelector('.standard-curve-table').clientHeight }
    })
    assert.ok(layout.fits && layout.controls && layout.table >= 96, JSON.stringify({ theme, ...layout }))
    if (screenshots) {
      await mkdir(screenshots, { recursive: true })
      await workspace.screenshot({ path: path.join(screenshots, `preview-1060-${theme}.png`) })
    }
  }
  const fail = route => route.fulfill({ status: 409, json: { detail: '拟合快照已变化，请重试' } })
  await page.route(`**${actionPath}`, fail)
  const failed = waitForAction('auto_correct')
  await apply.click()
  assert.equal((await failed).status(), 409)
  await page.getByText('拟合快照已变化，请重试', { exact: true }).waitFor()
  assert.equal(await standardValue('S2').inputValue(), '8')
  assert.equal(await standardValue('S3').inputValue(), '11')
  await page.unroute(`**${actionPath}`, fail)
  const success = waitForAction('auto_correct')
  await apply.click()
  const posted = await success
  assert.ok(posted.ok(), await posted.text())
  const referenceValues = [8, 11, ...sameNameValues.map(Number)]
  assert.deepEqual(posted.request().postDataJSON().references,
    [sample(line, 'S2'), sample(line, 'S3'), ...sameNameSamples].map((row, index) => ({
      acquisition_task_id: row.acquisition_task_id, sample_group_position: row.sample_group_position, standard_value: referenceValues[index],
    })))
  const corrected = latestCurve(await posted.json())
  assert.notEqual(snapshot(corrected).id, snapshot(line).id)
  assert.deepEqual(corrected.reference_samples.filter(row => row.sample_name === 'N1').map(row => row.reference_value),
    sameNameValues.map(Number))
  assert.notEqual(sample(corrected, 'QA-494').calculated_value, sample(line, 'QA-494').calculated_value)
  await preview.getByRole('button', { name: '只看已选（0）', exact: true }).waitFor()
  await search.fill('QA-494')
  const result = preview.locator('tbody td').nth(1)
  assert.equal(await result.innerText(), sample(corrected, 'QA-494').calculated_value.toFixed(corrected.decimal_places))
  console.log('PASS: multi-reference correction, invalid input, failed-save retry, refreshed values and 1060×680 light/dark controls')

  await workspace.getByRole('tab', { name: '标准列表', exact: true }).click()
  await workspace.focus()
  const nudge = waitForAction('adjust')
  await page.keyboard.press('Control+ArrowUp')
  const nudged = await nudge
  assert.ok(nudged.ok(), await nudged.text())
  assert.notEqual(latestCurve(await nudged.json()).workspace.points[0].adjusted_intensity,
    corrected.workspace.points[0].adjusted_intensity)
  await workspace.getByTestId('standard-curve-kpi-pending').waitFor()
  const refit = page.waitForResponse(response => new URL(response.url()).pathname === `${endpoint}/curves/L1/fit`
    && response.request().method() === 'POST')
  await workspace.getByRole('button', { name: '重新拟合', exact: true }).click()
  const refitted = await refit
  assert.ok(refitted.ok(), await refitted.text())
  await workspace.getByTestId('standard-curve-kpi-pending').waitFor({ state: 'hidden' })

  await page.reload()
  await page.getByTestId('workspace').waitFor()
  await loadCurve()
  await openPreview()
  await search.fill('S2')
  const reference = preview.getByRole('checkbox', { name: '选择校正参考 S2', exact: true })
  assert.equal(await reference.isChecked(), false)
  assert.ok(await apply.isDisabled())
  await reference.check()
  assert.equal(await standardValue('S2').inputValue(), '8')
  const restore = waitForAction('restore_method')
  await workspace.getByRole('button', { name: '全部还原', exact: true }).click()
  const restored = await restore
  assert.ok(restored.ok(), await restored.text())
  const restoredLine = latestCurve(await restored.json())
  assert.deepEqual(restoredLine.workspace.points.map(point => point.adjusted_intensity), [1, 2, 3, 4])
  assert.ok(Math.abs(sample(restoredLine, 'QA-494').calculated_value - sample(line, 'QA-494').calculated_value) < 1e-6)
  assert.deepEqual(errors, [])
  console.log('PASS: manual nudge and refit, remembered values require selection, and restoring the method refreshes analysis')
} finally {
  await browser?.close()
  for (const child of children.reverse()) {
    if (child.exitCode != null || child.signalCode != null || child.pid == null) continue
    const exited = once(child, 'exit')
    child.kill()
    await exited
  }
  await rm(data, { recursive: true, force: true })
}
