import { useLayoutEffect, useRef, useState } from 'react'
import { Download } from 'lucide-react'
import { api, type PostProcessingRun } from '../../api'
import { FormFeedback, useFormFeedback } from '../../components/FormFeedback'
import { runPageAction } from '../../layout/runPageAction'

const runStatusLabel: Record<string, string> = {
  completed: '已完成',
  blocked: '已阻断',
  failed: '失败',
  pending: '等待中',
  running: '执行中'
}

export function RecentRecalculations({ runs }: { runs: PostProcessingRun[] }) {
  return <div className="postprocessing-run-section">
    <div className="postprocessing-list-heading">
      <div>
        <strong>最近运行</strong>
        <span>{runs.length} 个批次</span>
      </div>
    </div>
    <div className="postprocessing-run-list">
      {runs.length === 0 && <div className="postprocessing-empty compact">尚无转换或重算记录</div>}
      {runs.slice(0, 5).map((run) => (
        <div className="postprocessing-run" key={run.id}>
          <span>
            <strong title={run.id}>{run.id}</strong>
          </span>
          <em className={`run-status ${run.status}`}>{runStatusLabel[run.status] || run.status}</em>
          {Array.isArray(run.result?.blocked) && run.result.blocked.length > 0 &&
            <small>{run.result.blocked.map((item) => item.message ?? item.code).join('、')}</small>}
        </div>
      ))}
    </div>
  </div>
}

export type MatrixTarget = { exportBatch: string; format: 'txt' | 'csv' | 'excel'; filename: string }

type ExportProps = {
  token: string
  visible: boolean
  canExport: boolean
  runs: PostProcessingRun[]
  target: MatrixTarget
  onChange: (fields: Partial<MatrixTarget>) => void
  selectedSources: string[]
  busy: boolean
  setBusy: (busy: boolean) => void
  refresh: () => Promise<unknown>
  onToast: (message: string) => void
}

export function MatrixExport({ token, visible, canExport, runs, target, onChange, selectedSources,
  busy, setBusy, refresh, onToast }: ExportProps) {
  const { exportBatch, format, filename } = target
  const [directory, setDirectory] = useState('')
  const exportFeedback = useFormFeedback()
  const exportSelectionCount = exportBatch ? 1 : selectedSources.length
  const exporting = useRef<symbol | null>(null)
  useLayoutEffect(() => () => { exporting.current = null }, [token, visible, target, directory, selectedSources])

  const exportMatrix = async () => {
    if (busy || !canExport) return
    exportFeedback.clear()
    if (!directory.trim()) return exportFeedback.show('请输入输出目录', ['output_directory'])
    const recordIds = exportBatch ? [exportBatch] : selectedSources
    if (!recordIds.length) return onToast('请选择要导出的记录')
    const request = Symbol()
    exporting.current = request
    return runPageAction(onToast, '导出失败', async () => {
      await api.exportPostprocessing(token, {
        record_ids: recordIds,
        kind: 'result_matrix',
        format,
        output_directory: directory,
        filename,
        same_name_strategy: 'suffix'
      })
      if (request !== exporting.current) return
      onToast('矩阵已原子导出')
      await refresh()
    }, undefined, {
      setBusy,
      reportError: (error, fallback) => {
        if (request === exporting.current) exportFeedback.report(error, fallback, {
          postprocessing_output_directory_required: 'output_directory',
        })
      }
    })
  }

  return <section style={visible ? undefined : { display: 'none' }} className="surface postprocessing-surface postprocessing-export-surface" onChangeCapture={exportFeedback.clear}>
    <div className="surface-heading">
      <div>
        <h2>重算结果与已导入结果导出</h2>
      </div>
      <Download size={18} />
    </div>
    <FormFeedback feedback={exportFeedback} />
    <div className="postprocessing-export-grid">
      <label className="field">
        <span>文件格式</span>
        <select {...exportFeedback.field('format')} value={format} onChange={(event) => onChange({ format: event.target.value as typeof format })}>
          <option value="txt">文本（TXT）</option>
          <option value="csv">CSV</option>
          <option value="excel">Excel（XLS）</option>
        </select>
      </label>
      <label className="field postprocessing-directory-field">
        <span>输出目录</span>
        <input
          {...exportFeedback.field('output_directory')}
          value={directory}
          onChange={(event) => setDirectory(event.target.value)}
          placeholder="例如 C:\\Exports"
        />
      </label>
      <label className="field">
        <span>文件名</span>
        <input {...exportFeedback.field('filename')} value={filename} onChange={(event) => onChange({ filename: event.target.value })} />
      </label>
    </div>
    <div className="postprocessing-export-footer">
      <label className="field">
        <span>矩阵输出来源</span>
        <select {...exportFeedback.field('record_ids')} value={exportBatch} onChange={(event) => onChange({ exportBatch: event.target.value })}>
          <option value="">所选原始结果（DAT 数值 / PDT 峰值与背景）</option>
          {runs
            .filter((run) => run.status === 'completed' && run.result)
            .map((run) => (
              <option key={run.id} value={`recalc:${run.id}`}>
                重算批次 {run.id}
              </option>
            ))}
        </select>
      </label>
      <div>
        <strong>{exportSelectionCount} 条记录待导出</strong>
        <span>
          {exportBatch ? '使用所选重算批次数值' : '使用所选原始结果'}{' '}
          · 同名文件自动追加后缀
        </span>
      </div>
      <button
        className="primary-button"
        disabled={!canExport || !exportSelectionCount || busy}
        onClick={() => void exportMatrix()}
      >
        <Download size={15} />
        导出数据
      </button>
    </div>
  </section>
}
