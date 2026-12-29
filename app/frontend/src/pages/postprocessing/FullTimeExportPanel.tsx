import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Download } from 'lucide-react'
import { requestRaw } from '../../api/client'
import { NumericInput, reportInvalidNumericInput } from '../../components/NumericInput'
import { FormFeedback, useFormFeedback } from '../../components/FormFeedback'
import { OutputFileActions, OutputSourceSelect, useOutputSources } from './OutputSources'
import { saveFile } from '../../platform/files'

const endpoint = '/api/v1/postprocessing/full-time'

export function FullTimeExportPanel({ actionsTarget, token, canExport, onToast }: {
  actionsTarget?: HTMLElement | null
  token: string; canExport: boolean; onToast: (message: string) => void
}) {
  const catalog = useOutputSources(token, 'full-time', true)
  const { source, busy: opening } = catalog
  const sourceId = source?.id
  const [start, setStart] = useState(1)
  const [end, setEnd] = useState(1)
  const [busy, setBusy] = useState(false)
  const feedback = useFormFeedback()
  const { clear, report } = feedback
  const fields = useRef<HTMLDivElement>(null)
  const saving = useRef<AbortController | null>(null)
  const maxFrame = source && 'burn_count' in source ? source.burn_count : 0
  const method = catalog.options?.current_method
  useEffect(() => {
    setStart(1)
    setEnd(Math.max(1, maxFrame))
  }, [sourceId, maxFrame])
  useLayoutEffect(() => {
    setBusy(false)
    return () => {
      saving.current?.abort()
      saving.current = null
    }
  }, [token, sourceId, canExport])

  const validInterval = Number.isInteger(start) && Number.isInteger(end) && start >= 1 && start <= end && end <= maxFrame
  const unbound = source?.kind === 'sample' && source.method_bound === false
  const canSave = canExport && source && !unbound && validInterval && (source.kind !== 'cmt' || method)
  const exportBatch = async () => {
    if (saving.current || !canSave || opening || !reportInvalidNumericInput(fields.current)) return
    const operation = new AbortController()
    const isCurrent = () => saving.current === operation
    saving.current = operation
    setBusy(true)
    clear()
    try {
      const response = await requestRaw(`${endpoint}/export`, {
        method: 'POST',
        signal: operation.signal,
        timeoutMs: 300000,
        headers: { Authorization: `Bearer ${token}` },
        body: JSON.stringify({
          source_id: sourceId, start_frame: start, end_frame: end,
          method_version_id: source.kind === 'cmt' ? method?.id : undefined
        })
      })
      const name = source.name.replace(/\.cmt$/i, '').replace(/[<>:"/\\|?*\x00-\x1f]/g, '_').slice(0, 100)
      const path = await saveFile(await response.blob(), `${name || '批次'}-全时数据.xlsx`, isCurrent)
      if (isCurrent()) onToast(path ? `已导出 ${source.record_count} 条记录的全时数据` : '已取消保存')
    } catch (failure) {
      if (isCurrent()) report(failure, '全时数据导出失败', { full_time_source_missing: 'source_id', full_time_interval_invalid: ['start_frame', 'end_frame'] })
    } finally {
      if (isCurrent()) {
        saving.current = null
        setBusy(false)
      }
    }
  }

  return <section className="surface report-export" onChangeCapture={clear}>
    <OutputFileActions catalog={catalog} target={actionsTarget} disabled={busy} onChoose={clear} onRefresh={clear} onToast={onToast} />
    <div className="surface-heading"><h2>全时数据</h2></div>
    <div className="report-export-form" ref={fields}>
      <OutputSourceSelect catalog={catalog} disabled={busy} field={feedback.field('source_id')} />
      <label className="field"><span>起始帧</span><NumericInput key={`start-${sourceId}`} retainInvalidText {...feedback.field('start_frame')} aria-label="全时起始帧" min={1} max={maxFrame || 1} step={1}
        value={start} disabled={!maxFrame || busy || opening} onValueChange={setStart} /></label>
      <label className="field"><span>结束帧</span><NumericInput key={`end-${sourceId}`} retainInvalidText {...feedback.field('end_frame')} aria-label="全时结束帧" min={1} max={maxFrame || 1} step={1}
        value={end} disabled={!maxFrame || busy || opening} onValueChange={setEnd} /></label>
    </div>
    {source?.kind === 'cmt' && <p>{method ? `当前方法 ${method.name}（版本 ${method.version}）` : '请先打开用于解析 CMT 谱线的光谱方法。'}</p>}
    {source?.kind === 'sample' && <p>{unbound ? '此批次未绑定方法版本，无法按谱线导出。' : '使用采集时绑定的方法版本。'}</p>}
    {source && !validInterval && <p role="status">{maxFrame ? `请输入 1 至 ${maxFrame} 之间的有效曝光区间。` : '此批次缺少完整燃烧帧。'}</p>}
    <FormFeedback feedback={feedback} />
    <div className="report-format-actions">
      <button type="button" className="primary-button" disabled={!canSave || busy || opening} onClick={() => void exportBatch()}>
        <Download size={15}/>{busy ? '正在生成 Excel…' : '导出 Excel'}
      </button>
    </div>
  </section>
}
