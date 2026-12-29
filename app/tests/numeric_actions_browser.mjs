import assert from 'node:assert/strict'
import { withComponent } from './component_browser.mjs'

await withComponent(`
  import { createRoot } from 'react-dom/client'
  import { AnalysisStandards } from './pages/analysis/AnalysisStandards'
  const group = { line_id: 'Cu', management_sample: true, acquisition_task_id: 8, sample_name: 'D1', statistics: { mean: 3.2 } }
  const run = { id: 3, quality: { latest_snapshot: { groups: [group] } } }
  const line = { line_id: 'Cu', unit: '%', workspace: { points: [] }, snapshots: [{ id: 42 }] }
  window.actions = []
  createRoot(document.getElementById('root')).render(
    <AnalysisStandards controls={{ currentFit: true }} selected={run} curveLine={line} canCurve busy={false}
      curveAction={(id, payload) => window.actions.push(payload)} />
  )
`, async page => {
  const input = page.getByRole('textbox', { name: /给定含量/ })
  const save = page.getByRole('button', { name: '适配并保存标准强度' })
  for (const invalid of ['0', '', '1e', 'abc', '1e999']) {
    await input.fill('12.5')
    await input.fill(invalid)
    await input.blur()
    await save.click()
    assert.equal(await input.inputValue(), invalid)
    assert.equal(await input.evaluate(field => field.validity.valid), false)
    assert.deepEqual(await page.evaluate(() => window.actions), [])
  }
  await input.fill('0.75')
  await save.click()
  const actions = await page.evaluate(() => window.actions)
  assert.equal(actions.length, 1)
  assert.deepEqual([actions[0].action, actions[0].control_task_id, actions[0].control_value], ['adapt_control', 8, 0.75])
})
