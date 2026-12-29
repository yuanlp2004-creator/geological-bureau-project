import assert from 'node:assert/strict'
import path from 'node:path'
import { navigate, setWorkspaceTheme } from './contract_browser_support.mjs'
import { selectViewerFile, setViewerDisplayMode, spectrumCanvas, waitForSpectrumInk } from './legacy_desk_test_support.mjs'

async function plotColors(host, output, name) {
  const page = host.page()
  const colors = {}
  for (const theme of ['dark', 'light']) {
    await setWorkspaceTheme(page, theme)
    await waitForSpectrumInk(host)
    colors[theme] = await host.locator('.legacy-spectrum-visual').evaluate(panel => {
      const center = panel.closest('.legacy-view-center, .spectroscopy-spectrum')
      const style = selector => getComputedStyle(center.querySelector(selector))
      const title = style('.legacy-spectrum-banner, .capture-plot-readout')
      const plot = style('.spectrum-plot-stage')
      const board = getComputedStyle(panel).backgroundColor
      return {
        board: board === 'rgba(0, 0, 0, 0)' ? getComputedStyle(panel.parentElement).backgroundColor : board,
        surround: getComputedStyle(center).backgroundColor,
        toolbar: style('.legacy-observation-toolbar, .inspector-tools').backgroundColor,
        title: title.backgroundColor, text: title.color,
        strip: style('.legacy-grayscale text').fill,
        ticks: style('.plot-tick-label').fill, axis: style('.plot-axis').stroke,
        plot: plot.getPropertyValue('--plot-background-color').trim(),
        grid: plot.getPropertyValue('--plot-grid-color').trim(),
        curve: plot.getPropertyValue('--plot-priority-color').trim(),
      }
    })
    if (name) await page.screenshot({ path: path.join(output, name + '-' + theme + '.png'), scale: 'css' })
  }
  assert.notEqual(colors.dark.board, colors.light.board)
  return colors
}

async function checkLineView(page, host, label) {
  const select = host.getByLabel(label, { exact: true })
  await select.locator('option[value="A-none"]').waitFor({ state: 'attached', timeout: 8000 })
  const options = await select.locator('option').evaluateAll(nodes => nodes.filter(n => n.value).map(n => [n.value, n.textContent]))
  assert.equal(options[0][0], 'reference-baseline')
  const values = options.slice(1).map(([, text]) => Number(text.split(' ')[1]))
  assert.ok(values.length >= 3 && values.every(Number.isFinite))
  assert.deepEqual(values, [...values].sort((a,b) => a-b))
  const canvas = spectrumCanvas(host)
  const read = () => canvas.evaluate(({ dataset: d }) => [Number(d.xStart), Number(d.xEnd), Number(d.yStart), Number(d.yEnd)])
  const choose = async id => {
    await select.selectOption(id)
    await page.waitForFunction(({ label, id }) =>
      document.querySelector('select[aria-label="' + label + '"]')?.value === id
      && document.querySelector('[data-marker-key="' + id + '"]'), { label, id }, { timeout: 8000 })
    await waitForSpectrumInk(host)
  }
  const click = name => host.getByRole('button', { name, exact: true }).click({ timeout: 5000 })
  await choose('A-none')
  const original = await read()
  await click('区域放大')
  const cursors = () => host.locator('.spectrum-plot, .legacy-grayscale').evaluateAll(plots => plots.map(el => getComputedStyle(el).cursor))
  assert.deepEqual(await cursors(), ['zoom-in', 'zoom-in'])
  await click('十字线')
  assert.ok((await cursors()).every(cursor => cursor !== 'zoom-in'))
  await click('横向放大')
  await click('横向放大')
  await click('纵向放大')
  await page.waitForFunction(el => Number(el.dataset.yEnd) < 1000, await canvas.elementHandle(), { timeout: 5000 })
  const previous = await read()
  assert.ok(previous[1] - previous[0] < (original[1] - original[0]) / 3)
  assert.ok(previous[3] < original[3])
  await choose('AL')
  await page.waitForFunction(el => Number(el.dataset.xStart) <= 601 && Number(el.dataset.xEnd) >= 601,
    await canvas.elementHandle(), { timeout: 5000 })
  const after = await read()
  assert.ok(Math.abs((previous[1] - previous[0]) - (after[1] - after[0])) <= 1, JSON.stringify({previous, after}))
  assert.deepEqual(after.slice(2), previous.slice(2))
  return { previous, after }
}

async function checkStrip(capture, expected) {
  const band = capture.locator('.legacy-grayscale > rect[fill="white"]')
  await band.waitFor({timeout: 8000})
  await capture.page().waitForFunction(([el, target]) =>
    Math.abs(el.getBoundingClientRect().height - target) < 1, [await band.elementHandle(), expected], {timeout: 5000})
  const strip = await band.boundingBox()
  const readout = await capture.locator('.capture-plot-readout').boundingBox()
  const gap = strip.y - (readout.y + readout.height)
  assert.ok(Math.abs(gap - 6) < 0.5, JSON.stringify({gap, readout, strip}))
  const curve = await capture.locator('.spectrum-plot .plot-background').boundingBox()
  assert.ok(Math.abs(strip.x - curve.x) < 1 && Math.abs(strip.width - curve.width) < 1, JSON.stringify({strip, curve}))
  assert.ok(curve.height > 95, JSON.stringify(curve))
  return [strip.height, curve.height]
}

async function checkSearchCenters(page, host, preview, capture) {
  const select = host.getByRole('combobox', { name: capture ? '选择谱线' : '选择分析谱线', exact: true })
  await select.selectOption('A-none')
  await host.locator('[data-marker-key="A-none"]').first().waitFor({ state: 'attached' })
  const estimate = async (key, center) => {
    const pending = page.waitForResponse(response => response.url().endsWith('/completed-samples/1/concentrations')
      && response.request().method() === (key === 'save' ? 'GET' : 'POST'), { timeout: 8000 })
    if (key === 'save') await host.getByRole('button', { name: '保存位置', exact: true }).click()
    else await select.press(key)
    const response = await pending
    assert.ok(response.ok(), await response.text())
    if (key !== 'save') {
      const { turns } = response.request().postDataJSON()
      assert.equal(turns.length, 1)
      assert.equal(turns[0].turn_index, 0)
      const { positions } = turns[0]
      assert.deepEqual([positions['reference-baseline'], positions.AL, positions.IS, positions['A-none']],
        [502, 602, 702, center])
    }
    const copper = (await response.json()).rows.find(row => row.line_id === 'A-none')
    assert.equal(copper.expected_point_index, center)
    assert.equal(copper.point_index, 902)
    assert.equal(copper.peak_found, true)
    assert.equal(Math.round(copper.concentration), 79)
    await preview.locator(`li[title*="寻峰中心 ${center + 1}"][title*="峰位 903"]`).waitFor({ timeout: 5000 })
    assert.equal((await preview.innerText()).includes('临时校线'), key !== 'save')
  }
  await estimate('F5', 902)
  await estimate('Control+ArrowLeft', 901)
  if (capture) await estimate('save', 901)
  await estimate('F6', 902)
}

export async function checkSampleFeedback(page, checks, output) {
  await page.setViewportSize({width: 1440, height: 920})
  await navigate(page, 'analysis-tests', '样品摄谱', '[data-testid="sample-acquisition-page"]')
  const capture = page.getByTestId('sample-acquisition-page')
  await capture.locator('[data-task-id="1"] .task-open').click({timeout: 8000})
  const rail = capture.locator('.capture-record-table')
  const toggle = rail.getByRole('button', {name: '记录 1 的样品含量'})
  const preview = rail.getByRole('region', { name: '已完成样品含量' })
  await toggle.waitFor()
  assert.deepEqual(await rail.locator('th').allTextContents(), ['', '记录号', '样品编号', '含量'])
  assert.equal(await toggle.getAttribute('aria-expanded'), 'false')
  assert.equal(await capture.locator('.capture-concentrations').count(), 0)
  await waitForSpectrumInk(capture)
  const initial = await checkStrip(capture, 88)
  const palette = await plotColors(capture, output)
  await toggle.click()
  await preview.getByText(/79(?:\.0+)?\s/).waitFor({timeout: 8000})
  assert.match(await preview.innerText(), /A1/)
  assert.match(await preview.innerText(), /标准点不足/)
  assert.match(await preview.locator('li').filter({hasText: 'Ni'}).getAttribute('title'), /内标 Fe/)
  const captureValues = await preview.getByRole('list', {name: '元素浓度'}).locator('li').allTextContents()
  assert.equal(await toggle.getAttribute('aria-expanded'), 'true')
  assert.deepEqual(await checkStrip(capture, 88), initial)
  await page.screenshot({path: path.join(output, 'sample-concentrations.png'), scale:'css'})
  await page.setViewportSize({width:1060, height:680})
  const compact = await checkStrip(capture, 58)
  assert.ok(await rail.evaluate(node => node.scrollWidth <= node.clientWidth + 1))
  await page.screenshot({path:path.join(output, 'sample-compact.png'), scale:'css'})
  await checkSearchCenters(page, capture, preview, true)
  checks.push('摄谱 F5 同步定位线、内标线、分析线的中心。手调 Cu 至 902 后，保存前后均在 903 检出，F6 重新定位')
  await toggle.click()
  assert.equal(await preview.count(), 0)
  await page.setViewportSize({width:1240, height:760})
  const medium = await checkStrip(capture, 70)
  checks.push('左侧展开和收起 A1 的 Cu 含量、Zn 标准点不足、Ni 内标 Fe 失败原因。灰度带与曲线绘图高度 ' + JSON.stringify({initial,medium,compact}))
  checks.push('摄谱切换元素与放大镜 ' + JSON.stringify(await checkLineView(page, capture, '选择谱线')))
  await page.setViewportSize({width:1440, height:920})
  await navigate(page, 'analysis-tests', '样品分析', '.analysis-page')
  const analysis = page.locator('.analysis-page')
  await analysis.getByLabel('选择分析批次').selectOption('1', {timeout: 8000})
  assert.deepEqual(await plotColors(analysis, output, 'analysis'), palette)
  const samples = analysis.locator('.analysis-sample-rail')
  const first = samples.getByRole('button', {name: '记录 1 的样品含量'})
  const second = samples.getByRole('button', {name: '记录 2 的样品含量'})
  const values = samples.getByRole('list', {name: '元素浓度'})
  assert.deepEqual(await samples.locator('th').allTextContents(), ['', '记录号', '样品编号', '含量'])
  assert.equal(await first.getAttribute('aria-expanded'), 'false')
  await first.click()
  await values.waitFor()
  assert.deepEqual(await values.locator('li').allTextContents(), captureValues)
  assert.match(await values.locator('li').filter({hasText: 'Ni'}).getAttribute('title'), /内标 Fe/)
  await analysis.screenshot({path: path.join(output, 'analysis-concentrations.png'), scale: 'css'})
  await page.setViewportSize({width: 1060, height: 680})
  assert.ok(await samples.locator('.legacy-view-table-wrap').evaluate(node => node.scrollWidth <= node.clientWidth + 1))
  assert.ok(await first.evaluate(button => parseFloat(getComputedStyle(button, '::after').width) > 0 && button.clientWidth > 0))
  await checkSearchCenters(page, analysis, samples.getByRole('region', { name: '已完成样品含量' }), false)
  checks.push('分析临时移线和 F5、F6 使用当前中心刷新参考含量，未锁定单点')
  const requested = page.waitForResponse(response => response.url().endsWith('/concentrations'))
  await second.click()
  assert.equal((await (await requested).json()).sample_name, 'A2')
  await values.waitFor()
  assert.equal(await first.getAttribute('aria-expanded'), 'false')
  assert.equal(await second.getAttribute('aria-expanded'), 'true')
  assert.match(await samples.locator('tr[aria-selected=true]').innerText(), /A1/)
  await second.press('Enter')
  assert.equal(await values.count(), 0)
  assert.equal(await second.getAttribute('aria-expanded'), 'false')
  checks.push('分析含量与摄谱的 Cu 浓度、Zn 和 Ni 异常一致，展开 A2 时自动收起 A1 且仍选中 A1，可再次收起')
  await page.setViewportSize({width:1240, height:760})
  checks.push('分析切换元素与放大镜 ' + JSON.stringify(await checkLineView(page, analysis, '选择分析谱线')))
  await page.screenshot({path: path.join(output, 'sample-zoom.png')})
  await page.setViewportSize({width:1440, height:920})
  await navigate(page, 'analysis-tests', '谱图查看', '[data-testid="spectrum-viewer-page"]')
  const viewer = page.getByTestId('spectrum-viewer-page')
  await selectViewerFile(viewer, 'task:2')
  await setViewerDisplayMode(viewer, 'single')
  assert.deepEqual(await plotColors(viewer, output, 'viewer'), palette)
  checks.push('谱图查看和样品分析在明暗主题下与样品摄谱配色一致 ' + JSON.stringify(palette))
}
