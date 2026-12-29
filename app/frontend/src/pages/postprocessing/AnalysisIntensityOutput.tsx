import { SectionHeading } from '../../components/SectionHeading'
import { OutputFileActions, OutputSourceSelect, useOutputSources } from './OutputSources'
import { useEffect, useMemo, useState } from 'react'
import { Eye } from 'lucide-react'
import { request } from '../../api/client'
import { IntensityExportPanel } from './IntensityExportPanel'
import { ReportPreview, type ReportPreviewState } from '../reports/ReportOutput'

type Table = Array<Array<string | number | null>>
const escapeHtml = (value: unknown) => String(value ?? '').replace(/[&<>"']/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[char]!)

export function AnalysisIntensityOutput({ actionsTarget, token, hidden, canPrint, onToast }: {
  actionsTarget?: HTMLElement | null; token: string; hidden: boolean; canPrint: boolean; onToast: (message: string) => void
}) {
  const catalog = useOutputSources(token, 'intensity', !hidden)
  const active = catalog.source
  const runId = active?.kind === 'analysis' ? active.record_id : undefined
  const legacyId = active?.kind === 'pdt' ? active.record_id : undefined
  const legacyIds = useMemo(() => legacyId ? [legacyId] : [], [legacyId])
  const [busy, setBusy] = useState(false)
  const [revision, setRevision] = useState(0)
  const [previewData, setPreviewData] = useState<{ id: string; table?: Table; error?: string }>()
  const [previewState, setPreviewState] = useState<ReportPreviewState | null>(null)
  const id = active?.id
  const { table, error: tableError } = previewData && previewData.id === id ? previewData : {}
  const reload = () => setRevision(value => value + 1)
  useEffect(() => {
    setPreviewData(undefined)
    setPreviewState(null)
    if (!id) return
    const controller = new AbortController()
    void request<{ table: Table }>(legacyIds.length ? '/api/v1/postprocessing/legacy-intensity-output' : `/api/v1/analyses/runs/${runId}/intensity-output`, {
      method: 'POST', signal: controller.signal, headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(legacyIds.length ? {record_ids: legacyIds} : { save_intensity: false, print_intensity: false, print_to_text: false, save_positions: false })
    }).then(result => {
      if (!controller.signal.aborted) setPreviewData({ id, table: result.table })
    }).catch(failure => {
      if (!controller.signal.aborted) setPreviewData({ id, error: failure instanceof Error ? failure.message : '无法读取强度表' })
    })
    return () => controller.abort()
  }, [token, id, runId, legacyIds, revision])
  const title = active ? `${active.name || `分析 ${active.id}`} · 强度表` : '强度表'
  const method = active?.kind === 'analysis' ? `${active.method_name} v${active.method_version}` : 'PDT'
  const preview = () => {
    if (!table) return
    const markup = table.map((row, index) => `<tr>${row.map(value => `<${index ? 'td' : 'th'}>${escapeHtml(value)}</${index ? 'td' : 'th'}>`).join('')}</tr>`).join('')
    setPreviewState({ kind: 'intensity', title: `${title}预览`, html: `<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8"><title>${escapeHtml(title)}</title><style>body{font-family:"Microsoft YaHei",sans-serif;color:#243b53;padding:12px;background:white}h2{margin:0 0 12px}table{border-collapse:collapse;width:100%;font-size:12px}th,td{border:1px solid #cbd5e1;padding:8px;text-align:right;white-space:nowrap}th{background:#eef2f6}th:first-child,td:first-child{text-align:left}p{font-size:12px;color:#52677c}</style></head><body><h2>${escapeHtml(title)}</h2><p>${escapeHtml(method)} · ${table.length - 1} 行强度数据</p><table>${markup}</table></body></html>` })
  }
  return <div className="page-content reports-page intensity-report-page refined-page remaining-page" style={hidden ? { display: 'none' } : undefined} data-testid="analysis-intensity-output">
    <OutputFileActions catalog={catalog} target={actionsTarget} disabled={busy} onChoose={reload} />
    <div className="reports-grid">
      <section className="surface report-builder">
        <div className="surface-heading"><SectionHeading title="数据来源" /></div>
        <OutputSourceSelect catalog={catalog} disabled={busy} />
        {!id && !catalog.busy && <p>请选择已完成的分析批次，或打开新旧版 PDT、GINT 或强度 JSON 文件。</p>}
      </section>
      {(runId || legacyIds.length > 0) && <section className="surface report-output intensity-preview">
        <div className="surface-heading"><h2>强度表预览</h2>{table && <span className="state-chip">{table.length - 1} 行</span>}</div>
        {table ? <>
          <div className="intensity-table-scroll"><table><thead><tr>{table[0].map((value, index) => <th key={index}>{value}</th>)}</tr></thead>
            <tbody>{table.slice(1, 6).map((row, index) => <tr key={index}>{row.map((value, column) => <td key={column}>{value}</td>)}</tr>)}</tbody></table></div>
          <div className="report-format-actions"><button className="secondary-button" onClick={preview}><Eye size={16}/>预览</button>{table.length > 6 && <span className="intensity-output-note">此处展示前 5 行，预览和输出包含全部数据。</span>}</div>
        </> : tableError ? <p role="alert">{tableError}，请刷新或重新选择批次。</p>
          : <div role="status" className="empty-state">正在读取强度表…</div>}
      </section>}
    </div>
    {id && <IntensityExportPanel token={token} runId={runId} legacyIds={legacyIds} hidden={hidden} disabled={!table || catalog.busy} canPrint={canPrint} onBusyChange={setBusy} onToast={onToast}/>}
    <ReportPreview previewLoading={null} previewState={hidden ? null : previewState} closePreview={() => setPreviewState(null)}/>
  </div>
}
