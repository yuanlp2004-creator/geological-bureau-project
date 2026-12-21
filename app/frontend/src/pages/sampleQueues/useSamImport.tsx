import { useEffect, useRef, useState } from 'react'
import { ApiError } from '../../api/client'
import type { SamEncoding } from '../../api/sampleQueues'
import { ViewerDialog } from '../spectra/ViewerDialog'

type Difference = { line: number; gb18030: string | null; utf8: string | null }
type Preview = { filename: string; differences: Difference[] }

type QueueRow = { name: string; post_name?: string | null; repeats: number }
type QueuePreview = {
  queue_id: number
  queue_name: string
  same_source: boolean
  revision: string
  current_count: number
  incoming_count: number
  differences: { line: number; current: QueueRow | null; incoming: QueueRow | null }[]
}
type Choice = 'cancel' | 'edit' | 'replace'
const rowText = (item: QueueRow | null) => item
  ? `${item.name || '空样'}${item.post_name ? `（采后 ${item.post_name}）` : ''} × ${item.repeats}` : '—'

export function useQueueImportPreview() {
  const [preview, setPreview] = useState<(QueuePreview & { filename: string }) | null>(null)
  const pending = useRef<((choice: Choice) => void) | null>(null)
  const mounted = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      pending.current?.('cancel')
      pending.current = null
    }
  }, [])
  const finish = (choice: Choice) => {
    const resolve = pending.current
    pending.current = null
    setPreview(null)
    resolve?.(choice)
  }
  const compareQueue = async (filename: string, error: unknown) => {
    if (!(error instanceof ApiError) || error.code !== 'queue_import_confirmation_required') throw error
    const details = error.details as QueuePreview
    if (!details?.revision || !Array.isArray(details.differences)) throw error
    if (!mounted.current) return null
    const choice = await new Promise<Choice>(resolve => {
      pending.current = resolve
      setPreview({ ...details, filename })
    })
    return choice === 'cancel' ? null : { choice, ...details }
  }
  const queuePreview = preview && <ViewerDialog title="核对样号表" onClose={() => finish('cancel')}>
    <div className="sam-encoding-preview">
      <p>「{preview.filename}」{preview.same_source ? '曾导入此队列，当前内容已改动' : '与已有草稿同名'}。
        替换将覆盖队列 #{preview.queue_id}「{preview.queue_name}」。</p>
      <p>原表 {preview.current_count} 项，文件 {preview.incoming_count} 项，差异 {preview.differences.length} 项。</p>
      {preview.differences.length > 0 && <div className="sam-encoding-differences" tabIndex={0}>
        <table aria-label="样号表导入差异">
          <thead><tr><th scope="col">顺序</th><th scope="col">当前队列</th><th scope="col">文件内容</th></tr></thead>
          <tbody>{preview.differences.map(row => <tr key={row.line}>
            <th scope="row">{row.line}</th><td>{rowText(row.current)}</td><td>{rowText(row.incoming)}</td>
          </tr>)}</tbody>
        </table>
      </div>}
      <div className="sam-encoding-actions">
        <button type="button" className="secondary-button" onClick={() => finish('cancel')}>取消</button>
        <button type="button" className="secondary-button" onClick={() => finish('edit')}>继续编辑原表</button>
        <button type="button" className="primary-button" onClick={() => finish('replace')}>按文件替换</button>
      </div>
    </div>
  </ViewerDialog>
  return { compareQueue, queuePreview }
}

export function useSamImport() {
  const [preview, setPreview] = useState<Preview | null>(null)
  const pending = useRef<((choice: SamEncoding | null) => void) | null>(null)
  const mounted = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      pending.current?.(null)
      pending.current = null
    }
  }, [])

  const finish = (encoding: SamEncoding | null) => {
    const resolve = pending.current
    pending.current = null
    setPreview(null)
    resolve?.(encoding)
  }

  const importSam = async <T,>(filename: string, submit: (encoding?: SamEncoding) => Promise<T>): Promise<T | null> => {
    try {
      return await submit()
    } catch (error) {
      if (!(error instanceof ApiError) || error.code !== 'sam_encoding_ambiguous') throw error
      const differences = (error.details as { differences?: Difference[] } | undefined)?.differences
      if (!Array.isArray(differences) || !differences.length) throw error
      if (!mounted.current) return null
      const encoding = await new Promise<SamEncoding | null>(resolve => {
        pending.current = resolve
        setPreview({ filename, differences })
      })
      return encoding ? submit(encoding) : null
    }
  }

  const samPreview = preview && <ViewerDialog title="确认 SAM 样号" onClose={() => finish(null)}>
    <div className="sam-encoding-preview">
      <p><strong>{preview.filename}</strong> 有 {preview.differences.length} 行样号读法不同，请选择正确的一列。</p>
      <div className="sam-encoding-differences" tabIndex={0}>
        <table aria-label="不同编码的样号预览">
          <thead><tr><th scope="col">文件行号</th><th scope="col">GB18030</th><th scope="col">UTF-8</th></tr></thead>
          <tbody>{preview.differences.map(row => <tr key={row.line}>
            <th scope="row">{row.line}</th>
            <td>{row.gb18030 ?? '—'}</td><td>{row.utf8 ?? '—'}</td>
          </tr>)}</tbody>
        </table>
      </div>
      <div className="sam-encoding-actions">
        <button type="button" className="secondary-button" onClick={() => finish(null)}>取消</button>
        <button type="button" className="secondary-button" onClick={() => finish('gb18030')}>使用 GB18030</button>
        <button type="button" className="secondary-button" onClick={() => finish('utf-8-sig')}>使用 UTF-8</button>
      </div>
    </div>
  </ViewerDialog>

  return { importSam, samPreview }
}
