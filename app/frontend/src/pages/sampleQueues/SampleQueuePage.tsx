import { runPageAction } from '../../layout/runPageAction'
import type { RegisterDirtyGuard } from '../../layout/navigationGuard'
import { useConfirmation } from '../../components/ActionConfirmation'
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Download, Plus, RefreshCw, Trash2, FolderOpen } from 'lucide-react'
import { api, saveFile, type SampleQueue } from '../../api'
import type { MethodConditions } from '../../api/methods'
import type { SamEncoding } from '../../api/sampleQueues'
import { NumericInput as EmptyableNumberInput, reportInvalidNumericInput } from '../../components/NumericInput'
import { FormFeedback, useFormFeedback } from '../../components/FormFeedback'
import { SampleNumberTable } from './SampleNumberTable'
import { useQueueImportPreview, useSamImport } from './useSamImport'
import { SectionHeading } from '../../components/SectionHeading'
import { assertSampleGridWritable, nextSampleName, type SampleGridChange } from '../../components/sampleGridFlow'
import { extractMethodStandardNames } from '../../components/sampleSemanticRole'

export const discardSampleEntry = {
  title: '样号尚未入表',
  message: '刚输入的样号还没有加入队列。放弃这次输入吗？',
  confirmLabel: '放弃输入',
  cancelLabel: '继续录入',
}

export function SampleQueuePage({ token, onToast, entryRequest = 0, confirmation, onBusyChange, onPendingChange, insertion, registerDirtyGuard }: {
  token: string
  onToast: (message: string) => void
  entryRequest?: number
  confirmation?: { target: HTMLElement | null; onConfirm: (queue: SampleQueue) => void }
  onBusyChange?: (busy: boolean) => void
  onPendingChange?: (pending: boolean) => void
  registerDirtyGuard?: RegisterDirtyGuard
  insertion?: { queueId: number; itemId: number }
}) {
  const confirm = useConfirmation()
  const confirmInDialog = Boolean(confirmation)
  const standalone = !confirmInDialog
  const [selectedItemId,setSelectedItemId]=useState<number|null>(insertion?.itemId??null)
  const [queues, setQueues] = useState<SampleQueue[]>([])
  const [selected, setSelected] = useState<SampleQueue | null>()
  const [inlineQueueId, setInlineQueueId] = useState<number | null>(null)
  const [name, setName] = useState('现场样品')
  const [entryName, setEntryName] = useState('')
  const [entryEdited, setEntryEdited] = useState(false)
  const pendingEntry = entryEdited && !!entryName.trim()
  const insertMode = !!insertion && insertion.queueId === selected?.id
  const anchor = selected?.items.findIndex(item => item.id === selectedItemId) ?? -1
  const [nameLength, setNameLength] = useState<10 | 12 | 20>(12)
  const [manualRepeats, setManualRepeats] = useState<number | null>(null)
  const [methodDefaults, setMethodDefaults] = useState<MethodConditions | null>(null)
  const [methodStandardNames, setMethodStandardNames] = useState<ReadonlySet<string>>(() => new Set())
  const { importSam, samPreview } = useSamImport()
  const { compareQueue, queuePreview } = useQueueImportPreview()
  const fileRef = useRef<HTMLInputElement>(null)
  const entryRef = useRef<HTMLInputElement>(null)
  const [entryBusy,setEntryBusy] = useState(false)
  const feedback = useFormFeedback()
  const [entryIndex, setEntryIndex] = useState(0)
  const [editingItem, setEditingItem] = useState(false)
  const [gridDirty, setGridDirty] = useState(false)
  const [loading, setLoading] = useState(true)
  const locked = entryBusy || editingItem || loading
  useLayoutEffect(() => { onBusyChange?.(locked); return () => onBusyChange?.(false) }, [locked, onBusyChange])
  useLayoutEffect(() => { onPendingChange?.(pendingEntry); return () => onPendingChange?.(false) }, [pendingEntry, onPendingChange])
  useLayoutEffect(() => {
    if (pendingEntry || gridDirty) return registerDirtyGuard?.(() => ({ reason: '样号尚未入表，确定放弃本次修改并离开？' }))
  }, [registerDirtyGuard, pendingEntry, gridDirty])
  useEffect(() => {
    let live = true
    setMethodDefaults(null)
    setMethodStandardNames(new Set())
    void api.currentMethod(token).then(({ referenced_version: version }) => {
      if (!live) return
      setMethodDefaults(version?.conditions ?? null)
      setMethodStandardNames(extractMethodStandardNames(version?.lines))
    }).catch(() => {})
    return () => { live = false }
  }, [token])
  const repeatsFor = (sampleName: string) => {
    if (manualRepeats !== null) return manualRepeats
    const prefix = sampleName.trim().charAt(0).toUpperCase()
    return (prefix === 'S' ? methodDefaults?.standard_repeats
      : prefix === 'D' ? methodDefaults?.control_repeats : methodDefaults?.sample_repeats) ?? 1
  }
  const repeats = repeatsFor(entryName)
  const handledEntry = useRef(0)
  useEffect(() => {
    if (!entryRequest || handledEntry.current === entryRequest || loading || locked) return
    handledEntry.current = entryRequest
    entryRef.current?.focus()
  }, [entryRequest, loading, locked])

  const load = useCallback((keepSelection = false) => {
    return runPageAction(onToast, '无法读取样品队列',
      () => Promise.all([api.sampleQueues(token), api.currentSampleQueue(token)]),
      ([next, currentQueue]) => {
        setQueues(next)
        setSelected(current => {
          const id = (confirmInDialog || keepSelection) && current !== undefined ? current?.id : insertion?.queueId ?? currentQueue?.id ?? current?.id
          return next.find(item => item.id === id) ?? null
        })
      }, { setBusy: setLoading })
  }, [token, onToast, insertion?.queueId, confirmInDialog])
  useEffect(() => {
    void load()
  }, [load])
  useEffect(() => {
    if (selected) setNameLength(selected.name_length)
  }, [selected?.id, selected?.name_length])
  const clearEntry = () => {
    setEntryEdited(false)
    setEntryName('')
  }

  const chooseQueue = async (queue: SampleQueue | null) => {
    if (locked || queue?.id === selected?.id || (pendingEntry && !await confirm(discardSampleEntry))) return
    feedback.clear()
    if (confirmInDialog) {
      clearEntry()
      setInlineQueueId(null)
      setSelected(queue)
      return
    }
    return runPageAction(onToast, '选择样号表失败', () => api.selectSampleQueue(token, queue?.id ?? null), () => {
      clearEntry()
      setInlineQueueId(null)
      setSelected(queue)
    }, { setBusy: setEntryBusy })
  }

  const changeNameLength = async (length: 10 | 12 | 20) => {
    if (locked) return
    feedback.clear()
    if (!selected) return setNameLength(length)
    return runPageAction(onToast, '样号长度切换失败',
      () => api.updateSampleQueue(token, selected.id,
        selected.items.map(item => ({ id: item.id, pre_name: item.pre_name, repeats: item.repeats })),
        length === 10 ? undefined : length),
      next => {
        setSelected(next)
        setNameLength(next.name_length)
        setQueues(current => current.map(item => item.id === next.id ? next : item))
      }, { setBusy: setEntryBusy, reportError: (error, fallback) => feedback.report(error, fallback, { sample_name_too_long: 'name_length' }) })
  }

  const importFile = (file: File) => {
    if (locked) return Promise.resolve()
    return runPageAction(onToast, '样号文件导入失败', async () => {
      if (pendingEntry && !await confirm(discardSampleEntry)) return
      const workbook = /\.xlsx$/i.test(file.name)
      if (workbook && file.size > 5_000_000) throw new Error('Excel 文件超过 5 MB。')
      return file.arrayBuffer().then(async buffer => {
        const bytes = new Uint8Array(buffer)
        let editing = false
        const read = async (encoding?: SamEncoding) => {
          const submit = (revision?: string) =>
            api.importSampleQueue(token, file.name, bytes, undefined, file.lastModified, encoding, revision)
          try { return await submit() }
          catch (error) {
            const decision = await compareQueue(file.name, error)
            if (!decision) return null
            if (decision.choice === 'replace') return submit(decision.revision)
            editing = true
            return api.sampleQueue(token, decision.queue_id)
          }
        }
        const next = workbook ? await read() : await importSam(file.name, read)
        if (!next) return
        if (!confirmInDialog) await api.selectSampleQueue(token, next.id)
        clearEntry()
        setInlineQueueId(null)
        setQueues((current) => [next, ...current.filter((item) => item.id !== next.id)])
        setSelected(next)
        onToast(editing ? '已打开原表，未替换样号' : `已导入 ${next.record_count} 条样品记录`)
      })
    }, undefined, { setBusy: setEntryBusy })
  }

  const chooseFile = async () => {
    if (locked) return
    const invoke = window.__TAURI__?.core?.invoke
    if (!invoke) { fileRef.current?.click(); return }
    setEntryBusy(true)
    try {
      const selected = await invoke<{name: string; bytes: number[]; last_modified: number} | null>('select_sample_file')
      if (selected) await importFile(new File([new Uint8Array(selected.bytes)], selected.name, {lastModified: selected.last_modified}))
    } catch (error) { onToast(error instanceof Error ? error.message : String(error)) }
    finally { setEntryBusy(false) }
  }

  const downloadQueue = async (queue: SampleQueue, format: 'xlsx' | 'sam') => {
    const result = await api.exportSampleQueue(token, queue.id, format)
    const filename = format === 'xlsx' ? `样号表-${queue.id}.xlsx` : `queue-${queue.id}.sam`
    const path = await saveFile(result.blob, filename)
    onToast(path ? `样号文件已保存：${path}` : '已取消保存')
  }

  const exportQueue = async (format: 'xlsx' | 'sam') => {
    if (pendingEntry) return saveEntry(insertMode, format)
    if (!selected || locked) return
    return runPageAction(onToast, '样号文件导出失败', () => downloadQueue(selected, format), undefined, { setBusy: setEntryBusy })
  }

  const saveEntry = async (insert: boolean, action: 'add' | 'confirm' | 'xlsx' | 'sam' = 'add') => {
    if (locked) return
    if (/^[./]/.test(entryName.trim())) {
      feedback.show('按回车执行录入命令，或清空样品名后继续。', [`items.${entryIndex}.pre_name`])
      return
    }
    if (!reportInvalidNumericInput(entryRef.current?.closest('.sample-entry-form'))) return
    feedback.clear()
    if (insert && anchor < 0) {
      feedback.show('请先选中一个样品，新样号将插在它前面。')
      return
    }
    const index = insert ? anchor : selected?.items.length ?? 0
    setEntryIndex(index)
    return runPageAction(onToast, selected ? '添加样品失败' : '创建队列失败', async () => {
      const items: Array<{id?: number; pre_name: string; repeats: number}> =
        selected?.items.map(({ id, pre_name, repeats }) => ({ id, pre_name, repeats })) ?? []
      const blank = entryName.trim().startsWith(',')
      items.splice(index, 0, { pre_name: blank ? '' : entryName, repeats: blank ? 0 : repeats })
      const next = selected ? await api.updateSampleQueue(token, selected.id, items)
        : await api.createSampleQueue(token, { name, name_length: nameLength === 10 ? undefined : nameLength, items })
      setSelected(next)
      setQueues(current => selected ? current.map(item => item.id === next.id ? next : item) : [next, ...current])
      // Persisted even if the subsequent selection fails. Retrying must not append it twice.
      setEntryEdited(false)
      advanceName(action === 'add')
      if (action === 'confirm' || (!selected && standalone)) {
        const queue = await api.selectSampleQueue(token, next.id)
        if (action === 'confirm' && queue) confirmation?.onConfirm(queue)
      }
      if (action === 'sam' || action === 'xlsx') {
        await runPageAction(onToast, '样号已入表，文件导出失败', () => downloadQueue(next, action))
      } else if (!selected && action === 'add') onToast('样品队列已创建')
    }, undefined, { setBusy: setEntryBusy, reportError: (error, fallback) => feedback.report(error, fallback, {
      sample_name_too_long: `items.${index}.pre_name`, repeat_invalid: `items.${index}.repeats`,
    }) })
  }

  const advanceName = (focus: boolean) => {
    const next = nextSampleName(entryName.trim())
    setEntryName([...next].length <= nameLength ? next : '')
    if (focus) requestAnimationFrame(() => { entryRef.current?.focus(); entryRef.current?.select() })
  }
  const entryCommand = async (insert = insertMode) => {
    if (locked) return
    const value=entryName.trim()
    if (value.startsWith('.')) { clearEntry();entryRef.current?.blur();onToast('样号录入已结束');return }
    if (value.startsWith('/')) {
      const item=selected?.items[selected.items.length-1]
      if (item && await deleteItem(item.id)) clearEntry()
      return
    }
    await saveEntry(insert)
  }

  const clearQueue = async () => {
    if (!selected || locked) return
    return runPageAction(onToast, '清空失败', async () => {
      if (!(await confirm({
        title: '清空样号队列',
        message: pendingEntry ? '清空当前队列并放弃刚输入的样号？' : '清空当前队列？',
        confirmLabel: '清空',
      }))) return
      const next = await api.clearSampleQueue(token, selected.id)
      clearEntry()
      setSelected(next)
      setQueues((current) => current.map((item) => (item.id === next.id ? next : item)))
      onToast('队列已清空')
    }, undefined, { setBusy: setEntryBusy })
  }

  const deleteItem = async (itemId: number) => {
    if (!selected || editingItem) return false
    let removed = false
    await runPageAction(onToast, '删除失败', () => api.deleteSampleItem(token, selected.id, itemId), next => {
      removed = true
      setSelected(next)
      setQueues((current) => current.map((item) => (item.id === next.id ? next : item)))
    }, { setBusy: setEntryBusy })
    return removed
  }

  const enableSkippedItem = async (itemId: number) => {
    if (!selected || locked || !reportInvalidNumericInput(entryRef.current?.closest('.sample-entry-form'))) return
    const skipped = selected.items.find(item => item.id === itemId)
    if (!skipped?.pre_name || skipped.repeats || skipped.spectrum_hash) return
    const count = repeatsFor(skipped.pre_name)
    await runPageAction(onToast, '修改重复次数失败', () => api.updateSampleQueue(token, selected.id,
      selected.items.map(({ id, pre_name, repeats }) => ({ id, pre_name, repeats: id === itemId ? count : repeats }))),
    next => {
      setSelected(next)
      setQueues(current => current.map(item => item.id === next.id ? next : item))
      onToast(`${skipped.pre_name} 已设为重复 ${count} 次`)
    }, { setBusy: setEntryBusy })
  }

  const writeGridCells = async (changes: SampleGridChange[], action: 'paste' | 'fill' | 'edit') => {
    if (entryBusy || loading) throw new Error(action === 'edit' ? '队列正忙，请稍后保存' : '队列正忙，请稍后粘贴。')
    if ((action !== 'edit' || changes.some(({ position }) => !selected?.items[position]?.pre_name))
      && !reportInvalidNumericInput(entryRef.current?.closest('.sample-entry-form'))) {
      throw new Error('请先修正重复次数。')
    }
    if (action === 'fill') assertSampleGridWritable(changes.map(cell => cell.position), selected?.items ?? [])
    const items: Array<{ id?: number; pre_name: string; repeats: number }> = (selected?.items ?? [])
      .map(item => ({ id: item.id, pre_name: item.pre_name, repeats: item.repeats }))
    const lastPosition = Math.max(...changes.map(cell => cell.position))
    while (items.length <= lastPosition) items.push({ pre_name: '', repeats: 0 })
    for (const { position, name: text } of changes) {
      if (/[\x00-\x1f\x7f-\x9f\u2028\u2029]/.test(text)) throw new Error(`第 ${position + 1} 项含有换行、制表符或其他控制字符。`)
      const trimmed = text.trim()
      const preName = action !== 'edit' && trimmed === ',' ? '' : trimmed
      const previous = selected?.items[position]
      if (previous?.pre_name === preName) continue
      assertSampleGridWritable([position], selected?.items ?? [])
      items[position] = {
        id: previous?.id, pre_name: preName,
        repeats: preName ? previous?.pre_name ? previous.repeats : repeatsFor(preName) : 0,
      }
    }
    setEntryBusy(true)
    try {
      const next = selected ? await api.updateSampleQueue(token, selected.id, items)
        : await api.createSampleQueue(token, { name, name_length: nameLength === 10 ? undefined : nameLength, items })
      if (!selected) setInlineQueueId(next.id)
      setSelected(next)
      setQueues(current => selected ? current.map(queue => queue.id === next.id ? next : queue) : [next, ...current])
      if (!selected && !confirmInDialog) {
        try { await api.selectSampleQueue(token, next.id) }
        catch {
          onToast('样号已保存到新队列，请重新选择该队列以将其设为当前队列。')
          return
        }
      }
      onToast(action === 'edit' ? '样号已修改' : `已${action === 'fill' ? '填充' : '粘贴'} ${changes.length} 个样号位置`)
    } finally { setEntryBusy(false) }
  }

  const confirmQueue = async () => {
    if (!confirmation || locked) return
    if (pendingEntry) return saveEntry(insertMode, 'confirm')
    if (!selected?.items.length) return
    return runPageAction(onToast, '选择样号表失败', () => api.selectSampleQueue(token, selected.id), queue => {
      if (queue) confirmation.onConfirm(queue)
    }, { setBusy: setEntryBusy })
  }

  return (
    <div className="page-content sample-queue-page refined-page remaining-page sample-queue-workspace">
      {confirmation?.target && createPortal(
        <button type="button" className="primary-button" disabled={(!selected?.items.length && !pendingEntry) || locked}
          onClick={() => void confirmQueue()}>确认</button>, confirmation.target
      )}
      <div className="sample-queue-grid">
        <section className="surface queue-context">
          <div className="surface-heading"><SectionHeading title="样品队列" /></div>
          <div className="queue-context-controls">
          <label className="field">
            <span>选择样品队列</span>
            <select
              value={selected?.id ?? ''}
              title={selected?.name}
              disabled={loading || locked}
              onChange={(event) => void chooseQueue(queues.find((queue) => queue.id === Number(event.target.value)) ?? null)}
            >
              <option value="" disabled hidden>{loading ? '正在读取…' : '选择已有队列'}</option>
              {queues.map((queue) => (
                <option key={queue.id} value={queue.id}>
                  {queue.name} · {queue.record_count} 条记录 · {queue.expanded_bands} 谱带
                </option>
              ))}
            </select>
          </label>
         <div className="page-intro-actions file-actions">
          <button type="button" className="secondary-button" disabled={locked} onClick={() => void chooseFile()}>
            <FolderOpen size={15} />打开样品号
          </button>
            <input ref={fileRef}
              type="file"
              accept=".xlsx,.sam,.txt"
              hidden
              disabled={locked}
              onChange={(event) => {
                const file = event.target.files?.[0]
                event.currentTarget.value = ''
                if (file) void importFile(file)
              }}
            />
          {selected && <button className="secondary-button" disabled={locked || loading} onClick={() => void chooseQueue(null)}>
            <Plus size={15} />新建队列
          </button>}
          <button className="secondary-button" onClick={() => void exportQueue('xlsx')} disabled={(!selected?.items.length && !pendingEntry) || locked}>
            <Download size={15} />导出 Excel
          </button>
          <button className="secondary-button" onClick={() => void exportQueue('sam')} disabled={(!selected && !pendingEntry) || locked}>
            <Download size={15} />
            导出 SAM
          </button>
          <button className="secondary-button" disabled={locked} onClick={() => void load(pendingEntry)}>
            <RefreshCw size={15} />
            刷新
          </button>
        </div></div></section>
        <section className="surface sample-editor">
          <div className="surface-heading">
            <div>
              <h2>{selected?.name ?? '新建队列'}</h2>
            </div>
            {selected && (
              <div className="page-intro-actions file-actions">
                <span className="status-chip">{selected.expanded_bands} 谱带</span>
                <button className="icon-button compact danger" title="清空队列" disabled={locked} onClick={() => void clearQueue()}>
                  <Trash2 size={16} strokeWidth={1.75} aria-hidden="true" />
                </button>
              </div>
            )}
          </div>
          <FormFeedback feedback={feedback} className="sample-entry-feedback" />
          <div className={selected ? 'sample-entry-form sample-entry-existing' : 'sample-entry-form'} onChangeCapture={feedback.clear}>
            <div className="sample-entry-fields">
              <label className="field small-field">
                <span>样号长度</span>
                <select {...feedback.field('name_length')} value={nameLength} disabled={locked} onChange={event => void changeNameLength(Number(event.target.value) as 10 | 12 | 20)}>
                  <option value={10} disabled={selected?.name_length !== 10}>旧版 10 字节</option>
                  <option value={12}>12 位</option>
                  <option value={20}>20 位</option>
                </select>
              </label>
              {!selected && (
                <label className="field">
                  <span>队列名称</span>
                  <input {...feedback.field('name')} value={name} onChange={(event) => setName(event.target.value)} />
                </label>
              )}
              <label className="field">
                <span>样品名</span>
                <input
                  {...feedback.field(`items.${entryIndex}.pre_name`)}
                  ref={entryRef}
                  value={entryName}
                  onChange={(event) => { setEntryEdited(true); setEntryName(event.target.value) }}
                  disabled={locked}
                  onKeyDown={event => { if (event.key==='Enter' && !event.nativeEvent.isComposing) { event.preventDefault();void entryCommand() } }}
                  placeholder="例如 A001 / S10"
                />
              </label>
              <label className="field small-field">
                <span>重复次数</span>
                <EmptyableNumberInput {...feedback.field(`items.${entryIndex}.repeats`)} min={1} max={10} step={1} value={repeats} disabled={locked}
                  onValueChange={value => { if (value !== repeats) setManualRepeats(value) }} />
              </label>
            </div>
            <div className="sample-entry-actions">
              <button type="button" className="primary-button" disabled={locked} onClick={() => void entryCommand(false)}>
                <Plus size={16} strokeWidth={1.75} aria-hidden="true" />
                {selected ? '添加样品' : '创建队列'}
              </button>
              {selected && <button type="button" className="secondary-button" disabled={locked || anchor < 0}
                title={anchor < 0 ? '请先选中已有样品' : `插入到第 ${anchor + 1} 项之前`}
                onClick={() => void entryCommand(true)}>插入样品</button>}
            </div>
          </div>
          <SampleNumberTable initialSelectedId={selected?.id === insertion?.queueId ? insertion?.itemId : undefined}
            onSelectionChange={setSelectedItemId} key={selected?.id === inlineQueueId ? 'new' : selected?.id ?? 'new'}
            items={selected?.items ?? []} methodStandardNames={methodStandardNames}
            onEnableSkipped={enableSkippedItem} repeatsFor={repeatsFor}
            onCellDirtyChange={setGridDirty}
            nameLength={selected?.name_length ?? nameLength} onDelete={deleteItem}
            onCommitCell={(position, name) => writeGridCells([{ position, name }], 'edit')}
            onPaste={writeGridCells} onEditingChange={setEditingItem} busy={entryBusy || loading} />
        </section>
      </div>
      {samPreview}
      {queuePreview}
    </div>
  )
}
