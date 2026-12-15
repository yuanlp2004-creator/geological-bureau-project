import { useEffect, useMemo, useRef, useState } from 'react'
import type { AnalysisOptions, AnalysisSampleOption } from '../../api'
import { calculationProfileLabel } from '../../components/calculationProfile'
import { NumericInput } from '../../components/NumericInput'
import { FormFeedback } from '../../components/FormFeedback'
import type { useAnalysisSetup } from './AnalysisSetup'
import './analysis-spectrum-picker.css'

type Setup = ReturnType<typeof useAnalysisSetup>
type PanelProps = {
  setup: Setup
  options: AnalysisOptions
  selection: NonNullable<Setup['selection']>
  busy: boolean
  canExecute: boolean
}

function AcquiredSpectra({ setup, options, busy }: PanelProps) {
  const { draft, change, feedback, toggleSamples } = setup
  const [query, setQuery] = useState('')
  const tasks = useMemo(() => {
    const methods = new Map(options.method_versions.map(item => [item.method_version_id, item]))
    const grouped = new Map<number, AnalysisSampleOption[]>()
    for (const sample of options.samples) {
      const group = grouped.get(sample.acquisition_task_id)
      if (group) group.push(sample)
      else grouped.set(sample.acquisition_task_id, [sample])
    }
    return [...grouped.values()].map(samples => {
      const first = samples[0]
      const id = first.acquisition_task_id
      const name = first.acquisition_task_name || `任务 #${id}`
      const method = methods.get(first.method_version_id)
      const version = method ? `${method.name} v${method.version}` : `版本 #${first.method_version_id}`
      const sampleName = [...new Set(samples.map(item => item.sample_name || '未编号'))].join('、')
      const search = `#${id} ${name} ${sampleName} ${version}`.toLowerCase()
      return { id, name, samples, version, sampleName, search }
    })
  }, [options])
  const selected = new Set(draft.sampleIds)
  const search = query.trim().toLowerCase()
  const visible = tasks.filter(item => item.search.includes(search))

  return <>
    <div className="analysis-picker-toolbar">
      <input type="search" value={query} placeholder="搜索任务、样号或方法" aria-label="搜索任务、样号或方法"
        onChange={event => setQuery(event.target.value)} />
      {options.legacy_sources.length > 0 && <button type="button" className="secondary-button" disabled={busy}
        onClick={() => change({ legacy: true })}>已存旧样品</button>}
    </div>
    <section className="analysis-picker-list" aria-label="选择采集记录"
      {...feedback.field('acquisition_sample_ids', 'method_version_id')}>
      <div className="analysis-picker-row analysis-picker-columns">
        <span>采集任务</span><span>样号</span><span>方法版本</span><span>重复序号</span>
      </div>
      {visible.map(({ id, name, samples, version, sampleName }) => {
        const count = samples.filter(item => selected.has(item.id)).length
        return <div key={id} data-task-id={id} className={`analysis-picker-row${count ? ' is-selected' : ''}`}>
          <label className="analysis-task-check" title={`#${id} · ${name}（共 ${samples.length} 条）`}>
            <input type="checkbox" checked={count === samples.length} disabled={busy}
              ref={input => { if (input) input.indeterminate = count > 0 && count < samples.length }}
              aria-label={`选择任务 #${id} · ${name}（共 ${samples.length} 条）`} onChange={() => toggleSamples(samples)} />
            <span><small>#{id}</small> {name}</span>
          </label>
          <span title={sampleName}>{sampleName}</span>
          <span title={version}>{version}</span>
          <div className="analysis-picker-repeats">
            {samples.length === 1
              ? <span data-sample-id={samples[0].id} title={`记录 #${samples[0].id}`}>{samples[0].repeat_index + 1}</span>
              : samples.map(item => <label key={item.id} data-sample-id={item.id} className="analysis-sample-check"
              title={`${item.sample_name || '未编号'} · 记录 #${item.id}`}>
              <input type="checkbox" checked={selected.has(item.id)} disabled={busy}
                aria-label={`${item.sample_name || '未编号'} · 重复 ${item.repeat_index + 1}`}
                onChange={() => toggleSamples([item])} />
              {item.repeat_index + 1}
            </label>)}
          </div>
        </div>
      })}
      {!visible.length && <p>{tasks.length ? '没有匹配的采集任务' : '暂无可分析的谱图，请先完成样品摄谱或打开样品文件。'}</p>}
    </section>
  </>
}

function LegacySpectra({ setup, options, busy }: PanelProps) {
  const { draft, change, feedback } = setup
  const methods = options.method_versions.filter(method => method.calculation_profile === 'legacy_2_0_2')
  const list = useRef<HTMLSelectElement>(null)
  useEffect(() => {
    list.current?.selectedOptions[0]?.scrollIntoView({ block: 'nearest' })
  }, [options.legacy_sources])
  return <>
    <div className="analysis-picker-toolbar">
      <select {...feedback.field('method_version_id')} aria-label="旧样品分析方法"
        value={draft.legacyMethod ?? ''} disabled={busy}
        onChange={event => change({ legacyMethod: Number(event.target.value) || null })}>
        <option value="">{methods.length ? '选择对应的兼容方法版本' : '暂无可用的旧版兼容方法'}</option>
        {methods.map(item => <option key={item.method_version_id} value={item.method_version_id}>
          {item.name} v{item.version}
        </option>)}
      </select>
      <button type="button" className="secondary-button" disabled={busy} onClick={() => change({ legacy: false })}>本机采集</button>
    </div>
    <select ref={list} multiple size={Math.min(10, Math.max(3, options.legacy_sources.length))} aria-label="旧样品记录"
      {...feedback.field('record_ids')} value={draft.legacyIds.map(String)} disabled={busy}
      onChange={event => change({ legacyIds: Array.from(event.target.selectedOptions, option => Number(option.value)) })}>
      {options.legacy_sources.map(item => <option key={item.id} value={item.id}>
        {item.source_filename || item.format.toUpperCase()} · #{item.id} · {item.sample_name || '未命名'} · 样号 {item.sample_no}
      </option>)}
    </select>
  </>
}

export function AnalysisRunForm(props: PanelProps) {
  const { setup, busy, canExecute, selection } = props
  const { draft, change, feedback, create } = setup
  const count = selection.ids.length
  return <form className="analysis-spectrum-picker" onSubmit={create} noValidate>
    {draft.legacy ? <LegacySpectra {...props} /> : <AcquiredSpectra {...props} />}
    <FormFeedback feedback={feedback} />
    <div className="analysis-picker-fields">
      {!draft.legacy && <>
        <label>批次名称
          <input {...feedback.field('name')} value={draft.name} disabled={busy} maxLength={120}
            placeholder={selection.name || '按任务自动命名'} onChange={event => change({ name: event.target.value })} />
        </label>
        <label>计算模式
          <select {...feedback.field('calculation_profile')} value={selection.profile} disabled={busy}
            onChange={event => change({ profile: event.target.value as typeof selection.profile })}>
            <option value="modern_v1">{calculationProfileLabel('modern_v1')}</option>
            <option value="legacy_2_0_2">{calculationProfileLabel('legacy_2_0_2')}</option>
          </select>
        </label>
      </>}
      <label className="analysis-picker-slow" title="每条谱线暂停，等待接受或放弃">
        <input {...feedback.field('slow_mode')} type="checkbox" checked={draft.slowMode} disabled={busy}
          onChange={event => change({ slowMode: event.target.checked })} />
        逐谱线慢进
      </label>
      {draft.slowMode && <label className="analysis-picker-timeout">慢进超时（秒）
        <NumericInput {...feedback.field('intervention_timeout_seconds')} min={0.05} max={86_400} step="any"
          value={draft.timeout} disabled={busy} onValueChange={value => change({ timeout: value })} />
      </label>}
    </div>
    <footer className="analysis-picker-footer">
      <span aria-live="polite">已选 <strong>{count}</strong> 条</span>
      <button type="button" className="secondary-button" disabled={busy || !count}
        onClick={() => change(draft.legacy ? { legacyIds: [] } : { sampleIds: [] })}>清空选择</button>
      <button type="submit" className="primary-button" disabled={busy || !canExecute}>
        {busy ? '正在打开…' : '打开谱图'}
      </button>
    </footer>
  </form>
}
