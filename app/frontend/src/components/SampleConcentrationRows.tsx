import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { request } from '../api/client'
import type { CompletedSampleConcentrations as Result } from '../api/coreResponses.generated'
import { ConcentrationValues } from './ConcentrationValues'

// The expanded record is independent of the selected spectrum and of row dragging.
export function useSampleConcentrationRows(available: (id: number) => boolean) {
  const list = useRef<HTMLDivElement>(null)
  const panelId = useId()
  const [expandedId, setExpandedId] = useState<number | null>(null)
  const expanded = expandedId !== null && available(expandedId)
  useLayoutEffect(() => {
    if (!expanded) { setExpandedId(null); return }
    const panel = list.current
    const detail = panel?.querySelector('tr.capture-concentration-detail')
    if (!panel || !detail) return
    // Scroll only the list, keeping the record visible as its values arrive.
    const observer = new ResizeObserver(() => {
      const viewport = panel.getBoundingClientRect()
      const top = detail.previousElementSibling!.getBoundingClientRect().top
      const bottom = detail.getBoundingClientRect().bottom
      const heading = panel.querySelector('thead')?.getBoundingClientRect().height ?? 0
      if (bottom > viewport.bottom) panel.scrollTop += Math.min(bottom - viewport.bottom, Math.max(0, top - viewport.top - heading))
    })
    observer.observe(detail)
    return () => observer.disconnect()
  }, [expanded, expandedId])

  function toggle(id: number, record: number) {
    const open = expanded && expandedId === id
    return <button type="button" aria-expanded={open} aria-controls={open ? panelId : undefined}
      aria-label={`记录 ${record} 的样品含量`} title={open ? '收起样品含量' : '展开样品含量'}
      onPointerDown={event => event.stopPropagation()}
      onClick={event => { event.stopPropagation(); setExpandedId(open ? null : id) }} />
  }
  function detail(id: number, values: ReactNode) {
    return expanded && expandedId === id &&
      <tr className="capture-concentration-detail"><td id={panelId} colSpan={4}>{values}</td></tr>
  }
  return { list, toggle, detail }
}

// Analysis may regroup repeats. Only the acquisition view knows the original repeat index up front.
type SampleIdentity = { id: number } & (
  | { task_id: number; repeat_index: number; method_version_id?: never }
  | { task_id?: number | null; method_version_id: number; repeat_index?: never }
)

export type PreviewTurnCenters = { turn_index: number; positions: Record<string, number> }

export function CompletedSampleConcentrations({ token, sample, name, inherited, centers }: {
  token: string; sample: SampleIdentity; name: string; inherited?: boolean; centers?: PreviewTurnCenters[]
}) {
  const [result, setResult] = useState<Result | string>()
  const { id, task_id, repeat_index, method_version_id } = sample
  const body = centers?.length ? JSON.stringify({ turns: centers }) : undefined
  useEffect(() => {
    const abort = new AbortController()
    setResult(undefined)
    const estimate = () => request<Result>(`/api/v1/analyses/completed-samples/${id}/concentrations`, {
      ...(body && { method: 'POST', body }),
      headers: { Authorization: `Bearer ${token}` }, signal: abort.signal,
    }).then(data => {
      if (abort.signal.aborted) return
      if (data.sample_id !== id || (task_id != null && data.task_id !== task_id)
        || (repeat_index != null && data.repeat_index !== repeat_index)
        || (method_version_id != null && data.method_version_id !== method_version_id)) {
        setResult('含量结果与样品不匹配')
      } else setResult(data)
    }).catch(error => {
      if (!abort.signal.aborted) setResult(error instanceof Error ? error.message : '读取样品含量失败')
    })
    // Coalesce repeated Ctrl+arrow nudges. Saving or switching samples cancels the pending preview.
    const timer = body ? window.setTimeout(estimate, 120) : undefined
    if (!body) void estimate()
    return () => { window.clearTimeout(timer); abort.abort() }
  }, [token, id, task_id, repeat_index, method_version_id, body])
  const repeat = typeof result === 'object' ? result.repeat_index : repeat_index
  const caption = repeat == null ? name : `${name} · 第 ${repeat + 1} 次`
  return <section className="spectrum-concentration-panel capture-concentrations" aria-label="已完成样品含量" aria-live="polite">
    <header title={`${caption}，按${body ? '当前调整的' : '摄谱保存或方法默认的'}中心在扫描范围内寻峰。正式结果以样品分析的合并结果为准`}>
      {caption}{body ? ' · 临时校线' : inherited && ' · 已沿用校正'}
    </header>
    {!result ? <span>正在计算含量…</span> : typeof result === 'string'
      ? <span className="spectrum-concentration-error">{result}</span>
      : <ConcentrationValues preview={result} byWavelength />}
  </section>
}
