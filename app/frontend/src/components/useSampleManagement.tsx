import { History, Trash2 } from 'lucide-react'
import { useLayoutEffect, useRef, useState, type PointerEvent } from 'react'
import { useConfirmation } from './ActionConfirmation'
import type { SampleChange } from '../api/acquisition'
import { chronologicalIds, insertSample } from './sampleOrder'
import './sample-management.css'

export type ManageSamples = (change: SampleChange, focusId?: number) => Promise<void>
type Row = { id: number; name: string; completed_at?: unknown }
type Marker = { id: number; after: boolean }

export function useSampleManagement(rows: Row[], selected: number | null, disabled: boolean,
  save: ManageSamples | undefined, onToast: (message: string) => void, runId?: number,
  readSources?: () => Promise<readonly { id: number; completed_at?: unknown }[]>) {
  const confirm = useConfirmation()
  const pending = useRef(false)
  const drag = useRef<{ id: number; pointer: number; start: number; moved: boolean } | null>(null)
  const [marker, setMarker] = useState<Marker | null>(null)
  const ids = rows.map(item => item.id)
  const identity = JSON.stringify([runId, ids, disabled])
  const generation = useRef(0)
  const cancel = () => { drag.current = null; setMarker(null) }
  useLayoutEffect(() => {
    generation.current++
    cancel()
    return () => { generation.current++ }
  }, [identity])

  const apply = async (sample_ids: number[], focusId?: number, remove?: Row) => {
    if (!save || disabled || pending.current) return
    const ticket = generation.current
    pending.current = true
    try {
      const analysis = runId != null
      if (remove && !await confirm({
        title: '删除样品',
        message: `从摄谱和分析的可用样品中删除「${remove.name || '未命名'}」（记录 #${remove.id}）？仅删除这一条，保留原始文件和历史分析。${analysis && sample_ids.length ? '其余样品将另建分析草稿。' : ''}`,
        confirmLabel: '确认删除',
      })) return
      if (generation.current !== ticket) return
      await save({ sample_ids, ...(remove && { remove_id: remove.id }),
        ...(analysis ? { analysis_run_id: runId } : { original_sample_ids: ids }) }, focusId)
    } catch (error) {
      onToast(error instanceof Error ? error.message : '更新样品列表失败')
    } finally { pending.current = false }
  }
  const restore = async () => {
    const ticket = generation.current
    if (disabled || pending.current || !await confirm({ title: '恢复检测时间顺序',
      message: '按检测时间从早到晚排列当前列表，替换已保存的手动顺序。', confirmLabel: '恢复顺序' })) return
    try {
      const sources = readSources ? await readSources() : rows
      if (ticket !== generation.current) return
      const chosen = new Set(ids)
      const next = chronologicalIds(sources.filter(item => chosen.has(item.id)))
      if (next.length !== ids.length) return onToast('样品列表已变化，请重新打开样品')
      if (next.every((id, i) => id === ids[i])) return onToast('当前已按检测时间排列')
      await apply(next, selected ?? undefined)
    } catch (error) { onToast(error instanceof Error ? error.message : '读取检测时间失败') }
  }
  const remove = () => {
    const index = rows.findIndex(item => item.id === selected)
    if (index < 0) return
    const next = ids.filter(id => id !== selected)
    void apply(next, next[index] ?? next[index - 1], rows[index])
  }
  const targetAt = (event: PointerEvent<HTMLTableRowElement>) => {
    const row = document.elementFromPoint(event.clientX, event.clientY)?.closest('tr[data-capture-sample]')
    if (!row || row.parentElement !== event.currentTarget.parentElement) return null
    const rect = row.getBoundingClientRect()
    return { id: Number(row.getAttribute('data-capture-sample')), after: event.clientY > rect.top + rect.height / 2 }
  }
  const rowProps = (id: number) => !save || disabled || rows.length < 2 ? {} : {
    'data-capture-sample': id,
    'data-insert-sample': marker?.id === id ? (marker.after ? 'after' : 'before') : undefined,
    onPointerDown(event: PointerEvent<HTMLTableRowElement>) {
      if (!event.isPrimary || event.button !== 0 || pending.current) return
      drag.current = { id, pointer: event.pointerId, start: event.clientY, moved: false }
      event.currentTarget.setPointerCapture(event.pointerId)
    },
    onPointerMove(event: PointerEvent<HTMLTableRowElement>) {
      const state = drag.current
      if (!state || event.pointerId !== state.pointer || (!state.moved && Math.abs(event.clientY - state.start) < 4)) return
      state.moved = true
      const panel = event.currentTarget.closest('.capture-record-table, .legacy-view-table-wrap')
      if (panel) {
        const box = panel.getBoundingClientRect()
        if (event.clientY < box.top + 24) panel.scrollTop -= 14
        if (event.clientY > box.bottom - 18) panel.scrollTop += 14
      }
      setMarker(targetAt(event))
    },
    onPointerUp(event: PointerEvent<HTMLTableRowElement>) {
      const state = drag.current
      if (!state || event.pointerId !== state.pointer) return
      cancel()
      if (!state.moved) return
      const target = targetAt(event)
      if (!target) return
      const next = insertSample(ids, state.id, target.id, target.after)
      if (next) void apply(next, state.id)
    },
    onPointerCancel: cancel,
    onLostPointerCapture: cancel,
  }
  const button = save && <span className="sample-management">
    <button type="button" aria-label="恢复检测时间顺序"
      title="按检测时间从早到晚排列" disabled={disabled || rows.length < 2} onClick={() => void restore()}><History size={15} /></button>
    <button type="button" className="sample-remove" aria-label="删除样品"
      title="删除选中的样品。拖动列表行可调整位置" disabled={disabled || selected === null} onClick={remove}><Trash2 size={15} /></button>
  </span>
  return { button, rowProps }
}
