import { useCallback, useEffect, useRef, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { request } from '../../api/client'
import { OpenLegacyFile, type LegacyOpened } from '../../components/OpenLegacyFile'
import { PageFileActions } from '../../components/PageFileActions'
import type { FeedbackField } from '../../components/FormFeedback'
import { feedbackError } from '../../layout/feedback'

type Tab = 'reports' | 'intensity' | 'full-time'
export type OutputSource = { id: string; name: string; record_count: number; created_at: string } & (
  | { kind: 'analysis'; record_id: number; method_name: string; method_version: number }
  | { kind: 'dat' | 'pdt'; record_id: number; source_sha256: string }
  | { kind: 'cmt'; burn_count: number; source_sha256: string }
  | { kind: 'sample'; burn_count: number; method_bound?: boolean; collection_position?: number; replaced?: boolean }
)
type Options = {
  sources: OutputSource[]
  current_method?: { id: number; name: string; version: number } | null
}
const labels = { reports: '报告数据', intensity: '分析批次', 'full-time': '全时批次' }

export function useOutputSources(token: string, tab: Tab, active: boolean) {
  const [options, setOptions] = useState<Options>()
  const [loading, setLoading] = useState(false)
  const [opening, setOpening] = useState(false)
  const [error, setError] = useState('')
  const generation = useRef(0)
  const load = useCallback(async (selection?: string, opened?: LegacyOpened) => {
    const current = ++generation.current
    const root = '/api/v1/postprocessing/'
    const catalog = root + 'output-sources/' + tab
    setLoading(true)
    setError('')
    try {
      const url = selection ? catalog + '/select' : tab === 'full-time' ? root + 'full-time' : catalog
      const next = await request<Options>(url, {
        headers: { Authorization: `Bearer ${token}` },
        ...(selection && { method: 'POST', body: JSON.stringify({ source_id: selection }) })
      })
      if (generation.current !== current) return
      if (opened) {
        const match = next.sources.find(item => item.kind === opened.format &&
          'source_sha256' in item && item.source_sha256 === opened.source_sha256)
        if (!match) throw new Error('未找到刚打开的数据，请刷新后重试')
        next.sources = [match, ...next.sources.filter(item => item.id !== match.id)]
      }
      setOptions(next)
      return next.sources[0]
    } catch (failure) {
      if (generation.current !== current) return
      if (opened) throw failure
      setError(feedbackError(failure, `无法读取${labels[tab]}`))
    } finally {
      if (generation.current === current) setLoading(false)
    }
  }, [token, tab])
  useEffect(() => {
    if (active) void load()
  }, [active, load])
  useEffect(() => () => { generation.current++ }, [load])
  return { token, tab, active, options, source: options?.sources[0], error, load,
    busy: loading || opening, setOpening }
}

type Catalog = ReturnType<typeof useOutputSources>
type CommonProps = { catalog: Catalog; disabled: boolean; onChoose?: (source: OutputSource) => void }

export function OutputFileActions({ catalog, disabled, target, onChoose, onRefresh, onToast, canReadAnalysis = true }: CommonProps & {
  target?: HTMLElement | null; onRefresh?: () => void; onToast?: (message: string) => void; canReadAnalysis?: boolean
}) {
  const { tab, active, token, load, setOpening, busy } = catalog
  const refresh = async (opened?: LegacyOpened) => {
    const first = await load(undefined, opened)
    if (first) onChoose?.(first)
  }
  return <PageFileActions target={target} hidden={!active}>
    <OpenLegacyFile token={token} purpose={tab} disabled={disabled || busy}
      onSample={tab !== 'full-time' ? undefined : async sample => {
        if (!sample.task_id) throw new Error('未找到样品文件对应的全时批次')
        const id = sample.full_time_source_id ?? `task:${sample.task_id}`
        const first = await load(id)
        if (!first || first.kind !== 'sample' || first.id !== id) throw new Error('未找到样品文件对应的全时批次')
        onChoose?.(first)
        if (sample.warning) onToast?.(sample.warning)
      }}
      onBusyChange={setOpening} onOpened={refresh} onOutput={tab === 'full-time' || !canReadAnalysis ? undefined : async result => {
        const first = await load(result.source_id)
        if (!first || first.kind !== 'analysis' || first.record_id !== result.run_id) throw new Error('未找到工作文件对应的分析批次')
        onChoose?.(first)
      }} />
    <button type="button" className="secondary-button" disabled={disabled || busy}
      onClick={() => { void refresh(); onRefresh?.() }}><RefreshCw size={16} />刷新</button>
  </PageFileActions>
}

function describe(item: OutputSource) {
  if (item.kind === 'analysis') {
    return `${item.name || '分析 ' + item.id}（分析批次，${item.record_count} 条） · ${item.method_name} v${item.method_version}`
  }
  if (item.kind === 'sample') {
    if (item.id.startsWith('session:')) return `${item.name}（样品摄谱，整批 ${item.record_count} 条）`
    if (item.id.startsWith('prepared:')) return `${item.name}（预备摄谱，整批 ${item.record_count} 条）`
    const position = item.replaced ? '已替换的历史记录，' : item.collection_position ? `预备摄谱第 ${item.collection_position} 条，` : ''
    return `${item.name}（${position}样品摄谱 #${item.id.slice(5)}，${item.record_count} 条）`
  }
  return `${item.name}（${item.kind.toUpperCase()}，${item.record_count} 条）`
}

export function OutputSourceSelect({ catalog, disabled, value, field, onChoose }: CommonProps & {
  value?: string; field?: ReturnType<FeedbackField>
}) {
  const { options, source, error, busy, tab, load } = catalog
  const id = value ?? source?.id ?? ''
  const items = options?.sources ?? []
  const counts = new Map<string, number>()
  for (const item of items) counts.set(item.name, (counts.get(item.name) ?? 0) + 1)
  const label = (item: OutputSource) => {
    if (counts.get(item.name) === 1 || !item.created_at) return describe(item)
    return `${describe(item)} · ${new Date(item.created_at).toLocaleString('zh-CN', { hour12: false })}`
  }
  const selected = items.find(item => item.id === id)
  const choose = async (key: string) => {
    const selected = await load(key)
    if (selected) onChoose?.(selected)
  }
  return <label className="field output-source-selector">
    <span>{labels[tab]}</span>
    <select {...field} aria-label={labels[tab]} value={id} disabled={disabled || busy || !items.length}
      title={selected && label(selected)} onChange={event => void choose(event.target.value)}>
      {!id && <option disabled value="">{busy ? '正在读取…' : items.length ? '请选择数据' : '暂无记录'}</option>}
      {items.map(item => <option key={item.id} value={item.id}>{label(item)}</option>)}
    </select>
    {error && <small role="alert" className="auth-error">{error}</small>}
  </label>
}
