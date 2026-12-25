import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import path from 'node:path'
import { call, navigate } from './contract_browser_support.mjs'

// Run only in the temporary database prepared by tests.test_work_files.
export async function checkMethodWorkFiles(page, checks, data, output) {
  const root = '/api/v1/methods'
  const current = await call(page, root + '/current')
  const published = (await call(page, root)).find(item => item.published_version)
  assert.ok(published)
  const draft = await call(page, root, { name: '方法库验证', conditions: { pre_excitation_seconds: 3 } })
  const stored = await call(page, root)
  await navigate(page, 'methods', '方法管理与参数', '.methods-page')
  const host = page.getByTestId('methods-page')
  const selector = host.getByLabel('选择编辑方法', { exact: true })
  const pre = host.getByLabel('预激时间 (s)', { exact: true })
  const action = name => page.getByTestId('page-heading').getByRole('button', { name, exact: true })
  const download = async (scope, id) => {
    const pending = page.waitForEvent('download')
    const response = page.waitForResponse(r => new URL(r.url()).pathname === root + '/work-file/export')
    await action(scope === 'method' ? '导出方法' : '备份方法库').click()
    const receipt = await response
    assert.equal(receipt.status(), 200, receipt.ok() ? '' : await receipt.text())
    assert.equal(new URL(receipt.url()).searchParams.get('method_id'), id == null ? null : String(id))
    const file = await pending
    assert.equal(path.extname(file.suggestedFilename()), '.mtd')
    const target = path.join(data, scope + '.MTD')
    await file.saveAs(target)
    const content = JSON.parse(await readFile(target, 'utf8'))
    assert.equal(content.format, 'geospectrum-method-v1')
    assert.equal(content.scope, scope)
    const entries = id == null ? stored : stored.filter(method => method.id === id)
    assert.deepEqual(content.methods.map(item => item.name).sort(), entries.map(item => item.name).sort())
    for (const entry of entries) {
      const archived = content.methods.find(item => item.name === entry.name)
      assert.equal(archived.versions.length, entry.latest_version)
    }
    return target
  }
  const open = async (container, file) => {
    const control = container.locator('[data-purpose="methods"]')
    await control.getByRole('button', { name: '打开方法文件', exact: true }).click()
    const input = control.getByRole('textbox')
    await input.fill(file)
    assert.ok(await input.evaluate(el => {
      const area = el.closest('dialog')?.getBoundingClientRect() ?? { left: 0, right: innerWidth }
      const box = el.closest('.legacy-open-panel').getBoundingClientRect()
      return box.left >= area.left && box.right <= area.right
    }), 'The method file panel must fit inside the window or modal')
    const pending = page.waitForResponse(r => r.url().endsWith('/settings/open-work-file'))
    await control.getByRole('button', { name: '打开并保存' }).click()
    const response = await pending
    assert.equal(response.status(), 200, await response.text())
    const result = await response.json()
    assert.ok(result.method_ids?.length)
    await input.waitFor({ state: 'hidden', timeout: 10000 })
    return result
  }
  await selector.selectOption(String(published.id))
  const single = await download('method', published.id)
  const library = await download('library')
  await page.screenshot({ path: path.join(output, 'method-files.png') })
  const viewport = page.viewportSize()
  await page.setViewportSize({ width: 1060, height: 680 })
  const bounds = await page.getByTestId('page-heading').evaluate(header => {
    const tabs = header.querySelector('.method-editor-tabs').getBoundingClientRect()
    const actions = header.querySelector('.file-actions').getBoundingClientRect()
    return { gap: actions.left - tabs.right, right: innerWidth - actions.right }
  })
  assert.ok(bounds.gap >= 0 && bounds.right >= 0, JSON.stringify(bounds))

  // Rename a QA-only draft so opening the backup must both reuse and restore methods.
  await call(page, root + '/' + draft.id, { name: '原库验证' }, 'PATCH')
  await host.getByRole('button', { name: '刷新', exact: true }).click()
  await selector.locator('option').filter({ hasText: '原库验证' }).waitFor({ state: 'attached' })
  await selector.selectOption(String(draft.id))
  await pre.fill('6')
  const writes = []
  const track = request => {
    if (/\/(work-file\/export|legacy-migration\/open-file|save|publish)$/.test(request.url())) writes.push(request.url())
  }
  page.on('request', track)
  await action('导出方法').click()
  const confirmation = page.getByRole('alertdialog', { name: '还有未保存的修改' })
  await confirmation.waitFor()
  await page.screenshot({ path: path.join(output, 'method-unsaved-1060.png') })
  await confirmation.getByRole('button', { name: '取消', exact: true }).click()
  const restored = await open(host, library)
  assert.equal(restored.created_count, 1)
  assert.equal(restored.method_ids.length, stored.length)
  assert.equal(await selector.inputValue(), String(draft.id))
  assert.equal(await pre.inputValue(), '6')
  const recovered = (await call(page, root)).find(item => item.name === draft.name)
  assert.ok(recovered && recovered.id !== draft.id && restored.method_ids.includes(recovered.id))
  assert.equal(recovered.version.state, 'draft')
  assert.equal(recovered.version.conditions.pre_excitation_seconds, 3)
  assert.equal(recovered.published_version, null)
  assert.equal(await selector.locator('option[value="' + recovered.id + '"]').count(), 1)
  await pre.fill('3')
  const reused = await open(host, single)
  assert.deepEqual(reused.method_ids, [published.id])
  assert.equal(reused.reused, true)
  assert.equal(await selector.inputValue(), String(published.id))
  await page.getByRole('navigation', { name: '常用快捷方式' }).getByRole('button', { name: '打开方法', exact: true }).click()
  const dialog = page.locator('.method-open-dialog')
  const again = await open(dialog, library)
  assert.deepEqual(again.method_ids, restored.method_ids)
  assert.equal(again.created_count, 0)
  const choice = dialog.getByLabel('选择要打开的方法')
  assert.equal(await choice.inputValue(), String(again.method_ids[0]))
  assert.equal(await choice.locator('option').filter({ hasText: '本次读取' }).count(), stored.length)
  await page.screenshot({ path: path.join(output, 'method-reopen-1060.png') })
  await dialog.getByRole('button', { name: '取消', exact: true }).click()
  page.off('request', track)
  assert.deepEqual(writes, [])
  const after = await call(page, root + '/current')
  assert.equal(after.method_id, current.method_id)
  assert.equal(after.version, current.version)
  await page.setViewportSize(viewport)
  checks.push('单方法与整库 MTD 下载、全部修订、未保存编辑保护、部分恢复为草稿、双入口重开复用且不切换运行方法')
}
