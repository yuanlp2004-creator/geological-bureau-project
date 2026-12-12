import assert from 'node:assert/strict'
import { call, navigate, setWorkspaceTheme } from './contract_browser_support.mjs'

export async function showMethodDeletion(page, methodName) {
  const method = await call(page, '/api/v1/methods', { name: methodName })
  await call(page, `/api/v1/methods/${method.id}/publish`, undefined, 'POST')
  if (await page.getByTestId('methods-page').isVisible()) {
    await page.getByRole('button', { name: '刷新', exact: true }).click()
  } else {
    await navigate(page, 'methods', '方法管理与参数', '[data-testid="methods-page"]')
  }
  const choice = page.getByLabel('选择编辑方法')
  await choice.selectOption(String(method.id))
  const remove = page.getByTitle('删除方法', { exact: true })
  const dialog = page.getByRole('alertdialog', { name: '删除方法', exact: true })
  const open = async () => {
    await remove.click()
    await dialog.waitFor()
    assert.match(await dialog.textContent(), /历史版本仍会保留/)
    assert.ok((await dialog.textContent()).includes(methodName))
    assert.equal(await dialog.getByRole('button', { name: '取消', exact: true })
      .evaluate(element => element === document.activeElement), true)
  }
  await open()
  return { method, choice, remove, dialog, open }
}

export async function checkMethodConfirmation(page, checks, capture = async () => {}) {
  const { method, choice, remove, dialog, open } = await showMethodDeletion(page, '删除确认复核')
  const methodUrl = `/api/v1/methods/${method.id}`
  const versions = await call(page, `${methodUrl}/versions`)
  assert.ok(versions.length > 0)
  const deleting = request => request.method() === 'DELETE' && new URL(request.url()).pathname === methodUrl
  let deleteCount = 0
  const trackDelete = request => { if (deleting(request)) deleteCount++ }
  page.on('request', trackDelete)
  try {
    for (const [theme, dismiss] of [
      ['light', () => dialog.getByRole('button', { name: '关闭确认', exact: true }).click()],
      ['dark', () => page.keyboard.press('Escape')],
      ['light', () => dialog.getByRole('button', { name: '取消', exact: true }).press('Enter')],
    ]) {
      await dismiss()
      await dialog.waitFor({ state: 'hidden' })
      assert.equal(await choice.inputValue(), String(method.id))
      assert.equal(await remove.evaluate(element => element === document.activeElement), true)
      assert.equal(deleteCount, 0)
      assert.equal((await call(page, methodUrl)).status, 'active')
      await setWorkspaceTheme(page, theme)
      await open()
      await capture(theme)
    }
    const response = page.waitForResponse(reply => deleting(reply.request()))
    await dialog.getByRole('button', { name: '删除', exact: true }).click()
    assert.deepEqual(await (await response).json(), { id: method.id, deleted: true })
    await dialog.waitFor({ state: 'hidden' })
    await choice.locator(`option[value="${method.id}"]`).waitFor({ state: 'detached' })
    assert.equal(deleteCount, 1)
    assert.deepEqual(await call(page, `${methodUrl}/versions`), versions)
  } finally {
    page.off('request', trackDelete)
  }
  checks.push('method confirmation uses the workspace theme; ×, Escape and Enter on Cancel preserve the method; Delete writes once and keeps versions')
}
