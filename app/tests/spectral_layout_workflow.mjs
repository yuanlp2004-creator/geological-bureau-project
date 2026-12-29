import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import path from 'node:path'
import { call, navigate, setWorkspaceTheme, openMethodLines } from './contract_browser_support.mjs'

export async function openSpectralExample(page) {
  const method = await call(page, '/api/v1/methods', { name: '谱线参数 · 模拟审阅' })
  const fixture = JSON.parse(await readFile(new URL('./fixtures/station17-line.json', import.meta.url), 'utf8'))
  const add = async (element, wave, line_type = 'analysis', options = {}) => {
    const saved = await call(page, `/api/v1/methods/${method.id}/lines`, {
      ...fixture, element, line_type, wavelength_nm: wave, actual_wavelength_nm: wave,
      standard_points: line_type === 'analysis' ? fixture.standard_points : [], ...options,
    })
    return saved.changed_line_id
  }
  const fe = await add('Fe', 253.1023, 'positioning')
  const ge = await add('Ge', 253.3062, 'internal_standard')
  const ag = await add('Ag', 254.3556, 'analysis', {
    actual_wavelength_nm: 254.3583, internal_standard_mode: 'line', internal_standard_line_id: ge,
    alignment_line_id: fe, lower_peak: 200, minimum_peak_ratio: 1.1, decimal_places: 3,
    standard_points: [0.023, 0.034, 0.064, 0.11, 0.21, 0.51, 1, 2, 5, 10].map((value, n) =>
      ({ name: 'S' + n, value, active: true })),
  })
  await add('B', 253.5)
  await add('Ge', 253.9256)
  await add('Sn', 254.0571)
  await add('Sn', 254.2102)
  await page.reload()
  await page.getByTestId('workspace').waitFor()
  await openMethodLines(page, method.id)
  const panel = page.getByTestId('spectral-lines-panel')
  await panel.locator(`[data-line-id="${ag}"].active`).waitFor()
  await panel.locator('.spectral-point').filter({ hasText: '(1, 901)' }).first().waitFor()
  return { panel, ag, ge, fe }
}

export async function checkSpectralLayout(page, checks, output) {
  const { panel, ag, ge, fe } = await openSpectralExample(page)
  const row = id => panel.locator(`[data-line-id="${id}"]`)
  const field = key => panel.locator(`[data-line-field="${key}"]`)
  assert.equal(await panel.locator('.spectral-line-list .spectral-line-card').count(), 7)
  assert.equal(await page.locator('.method-context-bar').count(), 0)
  const identity = panel.locator('.spectral-identity')
  const bar = panel.locator('.spectral-actions')
  assert.equal(await bar.getByRole('button', { name: /^(退出|更多)$/ }).count(), 0)
  assert.equal(await panel.locator('.spectral-position').innerText(), '3 / 7')
  assert.equal(await identity.locator('.spectral-frame-range strong').innerText(), '1–20 帧')
  assert.equal(await identity.locator('input, select').count(), 1)
  assert.equal(await field('element').textContent(), 'Ag')
  assert.match(await field('wavelength_nm').textContent(), /254\.3556$/)
  assert.equal(await field('actual_wavelength_nm').isEditable(), true)
  assert.equal(await panel.getByRole('button', { name: '确定', exact: true }).isDisabled(), true)
  assert.equal(await page.getByLabel('选择编辑方法').count(), 0)
  assert.equal(await panel.locator('.standard-points-detail,.spectral-flags,button.spectral-position').count(), 0)
  assert.equal(await panel.getByLabel('搜索谱线', { exact: true }).isVisible(), true)
  assert.equal(await panel.locator('.spectral-reference').isVisible(), true)
  assert.equal(await panel.getByRole('button', { name: /收起清单|展开谱线清单/ }).count(), 0)
  assert.deepEqual(await panel.locator('.spectral-form-grid label').evaluateAll(labels =>
    labels.map(label => (label.querySelector('span') ?? label).textContent.trim())), [
    '谱线类型', '对数坐标', '关键波段', '内标谱线', '定位谱线', '扫描点数', '背景位置', '峰值方式', '计算点数',
    '最低峰值', '最小倍数', '拟合方式', '小数位数',
  ])
  assert.match(await field('internal_standard_line_id').locator(':checked').textContent(), /^2 · Ge /)
  assert.match(await field('alignment_line_id').locator(':checked').textContent(), /^1 · Fe /)
  const points = panel.locator('.spectral-point')
  await points.nth(1).filter({ hasText: '(1, 902)' }).waitFor()
  assert.deepEqual(await points.allTextContents(), ['(1, 901)', '(1, 902)'])
  assert.equal(await field('enabled').count(), 0)
  assert.equal(await field('unit').count(), 0)
  assert.equal(await panel.getByRole('button', { name: '测量参数' }).count(), 0)
  const spacings = []
  for (const [width, height, theme] of [[1060, 680, 'dark'], [1240, 720, 'light'], [1440, 900, 'light'], [1920, 1080, 'dark']]) {
    await page.setViewportSize({ width, height })
    await setWorkspaceTheme(page, theme)
    await page.mouse.move(2, 2)
    await page.evaluate(() => document.fonts.ready)
    await page.screenshot({ path: path.join(output, `lines-${width}.png`) })
    const layout = await panel.evaluate(el => {
      const box = selector => el.querySelector(selector).getBoundingClientRect()
      const left = box('.spectral-form-grid .field:has([data-line-field="lower_peak"])')
      const right = box('.spectral-form-grid .field:has([data-line-field="minimum_peak_ratio"])')
      const grid = box('.spectral-form-grid')
      return {
        gap: right.left - left.right,
        outerGap: Math.max(left.left - grid.left, grid.right - right.right),
        widest: Math.max(...Array.from(el.querySelectorAll('.spectral-form-grid .field input, .spectral-form-grid select'),
          node => node.getBoundingClientRect().width)),
        bottom: box('.spectral-editor-surface').bottom,
        sameHeader: box('.spectral-meta').top < box('.spectral-wave').bottom,
        headingAbove: box('.spectral-measure-heading').bottom <= box('.spectral-form-grid').top,
        tableWidth: box('.standard-points-wrap').width,
        editorWidth: box('.spectral-editor-surface').width,
        toolbar: box('.spectral-actions').height,
        elementHeader: box('.spectral-columns button').height,
        badgeOverlap: [...el.querySelectorAll('.line-badges')].some(node =>
          node.getBoundingClientRect().right > node.previousElementSibling.getBoundingClientRect().left),
        overflow: [...el.querySelectorAll('.spectral-list-surface,.spectral-editor-surface,.standard-points-wrap,.spectral-form-grid,.spectral-identity,.spectral-wave,.spectral-exposure-block')]
          .filter(node => node.scrollWidth > node.clientWidth + 1).map(node => node.className),
        sameRow: Math.abs(box('[data-line-field="minimum_peak_ratio"]').top - box('[data-line-field="lower_peak"]').top) < 2,
      }
    })
    assert.ok(layout.widest > 100 && layout.widest <= 180, JSON.stringify({ width, layout }))
    assert.ok(layout.gap >= 24 && layout.gap >= layout.outerGap && (!spacings.length || layout.gap > spacings.at(-1).gap),
      JSON.stringify({ width, layout, spacings }))
    spacings.push({ width, gap: layout.gap })
    assert.ok(layout.overflow.length === 0 && layout.sameRow, JSON.stringify({ width, layout }))
    assert.ok(layout.elementHeader < 34 && !layout.badgeOverlap, JSON.stringify({ width, layout }))
    assert.ok(layout.sameHeader && layout.headingAbove && layout.tableWidth >= layout.editorWidth - 40 && layout.toolbar <= 50, JSON.stringify({ width, layout }))
    assert.ok(layout.bottom <= height - 28, JSON.stringify({ width, layout }))
  }
  checks.push('测量参数双栏间距随窗口扩大 ' + spacings.map(({ width, gap }) => `${width}px 窗口 ${Math.round(gap)}px`).join('，'))
  await page.setViewportSize({ width: 1440, height: 920 })
  await setWorkspaceTheme(page, 'light')
  const action = name => panel.getByRole('button', { name, exact: true }).click()
  await action('复位谱线')
  assert.equal(await field('actual_wavelength_nm').inputValue(), '254.3556')
  await points.nth(1).filter({ hasText: '(1, 901)' }).waitFor()
  assert.deepEqual(await points.allTextContents(), ['(1, 901)', '(1, 901)'])
  assert.equal(await panel.getByRole('button', { name: '复位谱线', exact: true }).isDisabled(), true)
  await field('lower_peak').fill('999')
  await action('取消')
  assert.equal(await field('actual_wavelength_nm').inputValue(), '254.3583')
  assert.equal(await field('lower_peak').inputValue(), '200')
  await action('增加谱线')
  assert.equal(await field('element').isEnabled(), true)
  await field('element').selectOption('Ag')
  await field('wavelength_nm').fill('159')
  await field('wavelength_nm').blur()
  assert.equal(await field('wavelength_nm').evaluate(input => input.checkValidity()), false)
  await field('wavelength_nm').fill('254.3355')
  await field('wavelength_nm').blur()
  assert.equal(await field('actual_wavelength_nm').inputValue(), '254.3355')
  await action('取消')
  assert.equal(await row(ag).getAttribute('aria-current'), 'true')
  await action('上一条谱线')
  assert.equal(await row(ge).getAttribute('aria-current'), 'true')
  await action('下一条谱线')
  assert.equal(await panel.locator('.spectral-position').innerText(), '3 / 7')
  assert.equal(await panel.locator('.line-toolbar [title="停用"],.line-toolbar [title="启用"]').count(), 0)
  assert.equal(await panel.locator('.spectral-reference .spectral-line-card').count(), 1)
  await action('筛选谱线')
  assert.deepEqual(await panel.getByLabel('按检出状态筛选').locator('option').allTextContents(), ['全部', '未检出'])
  await panel.getByLabel('按谱线类型筛选').selectOption('analysis')
  assert.equal(await row(ge).count(), 0)
  assert.equal(await row(ag).locator('.line-number').textContent(), '3')
  await field('lower_peak').fill('210')
  const follow = panel.getByRole('button', { name: /查看内标谱线/ })
  await follow.click()
  await page.getByRole('button', { name: '继续编辑', exact: true }).click()
  assert.equal(await field('lower_peak').inputValue(), '210')
  assert.equal(await row(ge).count(), 0)
  await follow.click()
  await page.getByRole('button', { name: '放弃修改', exact: true }).click()
  await panel.locator(`[data-line-id="${ge}"].active`).waitFor()
  await row(ag).click()
  await panel.getByRole('button', { name: /查看定位谱线/ }).click()
  await panel.locator(`[data-line-id="${fe}"].active`).waitFor()
  await panel.locator('.spectral-reference button').click()
  await panel.getByRole('region', { name: '参考基线摘要' }).waitFor()
  assert.match(await panel.locator('.detectability-card').innerText(), /\(1, \d+\)/)
  assert.equal(await panel.locator('.spectral-editor-surface input').count(), 0)
  await page.locator('.method-editor-tabs').getByRole('button', { name: '方法管理与参数' }).click()
  await page.getByLabel('选择编辑方法').waitFor()
  const methodUrl = '/api/v1/methods/' + await page.getByLabel('选择编辑方法').inputValue()
  await navigate(page, 'system', '用户与权限', '.auth-page')
  // 模拟已保存的校线结果。方法页只接受理论波长，不再手填实际波长。
  await call(page, methodUrl, { conditions: {
    reference_wavelength_nm: 313.4111, actual_reference_wavelength_nm: 313.4211
  } }, 'PATCH')
  await navigate(page, 'methods', '方法管理与参数', '.methods-page')
  const geometry = page.locator('.method-geometry')
  const offset = geometry.locator('.reference-offset-control output')
  const coordinates = geometry.locator('.reference-point')
  const shifted = offset.filter({ hasText: '0.0100 nm (2 点)' })
  const zero = offset.filter({ hasText: '0.0000 nm (0 点)' })
  await shifted.waitFor()
  assert.deepEqual(await geometry.getByRole('button').allTextContents(), ['偏移清零'])
  const theory = geometry.getByLabel('基线波长 (nm)', { exact: true })
  assert.equal(await geometry.getByText(/实际基线波长/).count(), 0)
  assert.equal(await geometry.locator('input[data-numeric-input]').count(), 2)
  assert.deepEqual(await coordinates.allTextContents(), ['(5, 1191)'])
  await geometry.screenshot({ path: path.join(output, 'reference.png') })
  await theory.fill('253.65')
  await zero.waitFor()
  assert.equal(await coordinates.textContent(), '(1, 770)')
  await theory.press('Escape')
  await shifted.waitFor()
  assert.equal(await theory.inputValue(), '313.4111')
  await theory.fill('')
  assert.equal(await coordinates.isVisible(), false)
  await theory.fill('313.4')
  await theory.fill('313.4111')
  await theory.blur()
  await shifted.waitFor()
  await theory.fill('160')
  await offset.filter({ hasText: '基线波长超出 CCD 范围' }).waitFor()
  assert.equal(await coordinates.textContent(), '—')
  await theory.press('Escape')
  await shifted.waitFor()
  await geometry.getByRole('button', { name: '偏移清零' }).click()
  await zero.waitFor()
  assert.equal(await coordinates.textContent(), '(5, 1191)')
  assert.equal((await call(page, methodUrl)).version.conditions.actual_reference_wavelength_nm, 313.4211)
  const saveResult = page.waitForResponse(r => r.url().endsWith(methodUrl + '/save') && r.request().method() === 'POST')
  await page.getByRole('button', { name: '保存', exact: true }).click()
  const cleared = await saveResult
  assert.equal(cleared.status(), 200, await cleared.text())
  assert.equal((await cleared.json()).version.conditions.actual_reference_wavelength_nm, 313.4111)
  await navigate(page, 'system', '用户与权限', '.auth-page')
  await call(page, methodUrl, { conditions: { actual_reference_wavelength_nm: 253.65 } }, 'PATCH')
  await navigate(page, 'methods', '方法管理与参数', '.methods-page')
  await offset.filter({ hasText: '不在同一 CCD' }).waitFor()
  assert.equal(await coordinates.textContent(), '(5, 1191)')
  await geometry.getByRole('button', { name: '偏移清零' }).click()
  await zero.waitFor()
  checks.push('恢复已保存偏移，单个基线坐标、撤销、越界、跨 CCD、偏移清零与保存通过')
  checks.push('已选方法免重复操作栏，旧版双列六行、短输入框、复位、撤销、前后切换和页签返回通过')
  checks.push('谱线原序号与引用跳转、筛选后保留草稿、双波长点位、独立只读基线及四种窗口布局通过')

  const legacy = await call(page, '/api/v1/methods', { name: '既有谱线保留验证' })
  const linesUrl = `/api/v1/methods/${legacy.id}/lines`
  const original = JSON.parse(await readFile(new URL('./fixtures/station17-line.json', import.meta.url), 'utf8'))
  const { changed_line_id: id } = await call(page, linesUrl, { ...original, enabled: false, unit: 'mg/g' })
  const beforeEdit = (await call(page, linesUrl)).lines.find(line => line.id === id)
  await page.reload()
  await page.getByTestId('workspace').waitFor()
  await openMethodLines(page, legacy.id)
  await row(id).getByText('未参与', { exact: true }).waitFor()
  await field('lower_peak').fill('250')
  const updated = page.waitForResponse(r => r.url().endsWith(`${linesUrl}/${id}`) && r.request().method() === 'PATCH')
  await action('确定')
  assert.ok((await updated).ok())
  const preserved = (await call(page, linesUrl)).lines.find(line => line.id === id)
  assert.equal(preserved.lower_peak, 250)
  assert.equal(preserved.enabled, false)
  assert.equal(preserved.unit, 'mg/g')
  assert.equal(preserved.actual_wavelength_nm, original.actual_wavelength_nm)
  assert.deepEqual(preserved.standard_points, beforeEdit.standard_points)
  checks.push('编辑历史未参与谱线保留原状态、独立单位、实际波长精度与标准点')
}
