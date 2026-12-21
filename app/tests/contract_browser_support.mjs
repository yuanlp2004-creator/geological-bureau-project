import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import path from 'node:path'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'

const app = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')

// 在已登录的隔离页面中调用真实 API，桌面密钥只留在页面与进程内存。
export async function call(page, url, body, method = body === undefined ? 'GET' : 'POST') {
  const result = await page.evaluate(
    /* 验证隔离桌面操作或处理测试响应。 */ async ({ url, body, method }) => {
      const config = window.__TAURI__?.core
        ? await window.__TAURI__.core.invoke('runtime_config')
        : null
      const response = await fetch(config ? `${config.api_base}${url}` : url, {
        method, headers: { 'Content-Type': 'application/json',
          Authorization: `Bearer ${sessionStorage.getItem('geospectrum.token')}`,
          ...(config ? { 'X-GeoSpectrum-Process-Key': config.process_key } : {}) },
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      })
      const text = await response.text()
      return { status: response.status, value: text ? JSON.parse(text) : null }
    },
    { url, body, method }
  )
  assert.ok(result.status >= 200 && result.status < 300, `${method} ${url}: ${JSON.stringify(result.value)}`)
  return result.value
}

export async function setWorkspaceTheme(page, theme) {
  const toggle = page.getByRole('button', { name: '切换明暗主题', exact: true })
  const pressed = String(theme === 'dark')
  if (await toggle.getAttribute('aria-pressed') !== pressed) await toggle.click()
  await page.waitForFunction(theme => document.documentElement.dataset.theme === theme
    && document.querySelector('.app-shell')?.dataset.theme === theme, theme)
  assert.equal(await toggle.getAttribute('aria-pressed'), pressed)
}

export async function startOperatorMeasurement(page, runId) {
  const url = `/api/v1/analyses/runs/${runId}`
  const root = `${url}/spectra/0/calibration`
  const reference = await call(page, `${root}?scope=reference&measurement_passes=1`)
  const lines = await call(page, `${root}?scope=all&measurement_passes=64`)
  assert.ok(reference.measurement_ready && lines.measurement_ready)
  return call(page, `${url}/start`, {calibration:{sample_position:0,passes:64,
    reference_source_key:reference.source_key,lines_source_key:lines.source_key}})
}

export async function calibrateOperatorDesk(page, host) {
  const action = name => host.getByRole('button', {name, exact:true})
  assert.ok(await action('开始测量').isDisabled())
  await action('校参考线').click()
  for (let pass = 1; pass <= 64; pass++) {
    const response = page.waitForResponse(reply => new URL(reply.url()).searchParams.get('measurement_passes') === String(pass)
      && new URL(reply.url()).searchParams.get('scope') === 'all')
    await action('校正谱线').click()
    const result = await response
    assert.ok(result.ok(), await result.text())
    if ((await result.json()).measurement_ready) return
  }
  throw new Error('The operator calibration did not converge')
}

// 使用既有键盘导航，避免悬停计时影响测试菜单的展开状态。
export async function navigate(page, group, label, selector) {
  const trigger = page.locator(`[data-navigation-group="${group}"]`)
  await trigger.focus()
  await trigger.press('ArrowRight')
  await page.getByRole('menuitem', { name: label }).click()
  await page.keyboard.press('Escape')
  await page.locator(selector).waitFor()
}

export async function openMethodLines(page, id) {
  await navigate(page, 'methods', '方法管理与参数', '.methods-page')
  const picker = page.getByLabel('选择编辑方法')
  await picker.locator(`option[value="${id}"]`).waitFor({ state: 'attached' })
  if (await picker.inputValue() !== String(id)) await picker.selectOption(String(id))
  await page.getByRole('navigation', { name: '方法视图' }).getByRole('button', { name: '分析谱线' }).click()
  await page.getByTestId('spectral-lines-panel').waitFor()
  return page.getByTestId('methods-page')
}

export async function openDeviceSettings(page) {
  await navigate(page, 'tools', '设备连接', '#device-panel-device')
  const panel = page.getByRole('tabpanel', { name: '连接与参数', exact: true })
  await panel.waitFor()
  return panel
}

export async function expandMigrationSource(panel) {
  const toggle = panel.locator('button.migration-source-toggle')
  if (await toggle.isVisible() && await toggle.getAttribute('aria-expanded') === 'false') await toggle.click()
}

// 在同一真实库贯通方法、队列、模拟采集、分析、报告与在线备份。
