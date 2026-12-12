import { runPageAction } from '../../layout/runPageAction'
import { SectionHeading } from '../../components/SectionHeading'
import { OpenLegacyFile } from '../../components/OpenLegacyFile'
import { LegacySourcePicker } from '../../components/LegacySourcePicker'
import { useCallback, useEffect, useState } from 'react'
import { AlertTriangle, Archive, CheckCircle2, RefreshCw, Upload } from 'lucide-react'
import { api, type AuthUser, type ResultMigrationDiagnostic, type ResultMigrationRun } from '../../api'
import { CopyableCode } from '../../components/InformationDisplay'
import { MigrationCheckList } from './MigrationCheckList'
import { MigrationLayout } from './MigrationLayout'
import { formatDateTime } from '../../components/dateFormat'
import { FormFeedback, useFormFeedback } from '../../components/FormFeedback'

export function ResultMigrationPage({
  token,
  currentUser,
  onToast
}: {
  token: string
  currentUser: AuthUser
  onToast: (message: string) => void
}) {
  const [diagnostic, setDiagnostic] = useState<ResultMigrationDiagnostic | null>(null)
  const [runs, setRuns] = useState<ResultMigrationRun[]>([])
  const [activeRun, setActiveRun] = useState<ResultMigrationRun | null>(null)
  const [batchRunId, setBatchRunId] = useState<string>()
  const [path, setPath] = useState('')
  const [busy, setBusy] = useState(false)
  const feedback = useFormFeedback()
  const canWrite = currentUser.permissions.includes('result-migration.write')

  const load = useCallback(() => {
    return runPageAction(onToast, '无法读取结果迁移状态', () => Promise.all([
      api.resultMigrationDiagnostics(token),
      api.resultMigrationRuns(token)
    ]), ([nextDiagnostic, nextRuns]) => {
      setDiagnostic(nextDiagnostic)
      setRuns(nextRuns.runs)
      setActiveRun((current) =>
        current ? (nextRuns.runs.find((item) => item.id === current.id) ?? current) : (nextRuns.runs[0] ?? null)
      )
    })
  }, [token, onToast])
  useEffect(() => {
    void load()
  }, [load])

  const stage = async () => {
    if (!path.trim() || !canWrite) return
    feedback.clear()
    return runPageAction(onToast, '结果文件暂存失败', () => api.stageResultMigration(token, path.trim()), next => {
      setBatchRunId(undefined)
      setActiveRun(next)
      setRuns((current) => [next, ...current.filter((item) => item.id !== next.id)])
      onToast('结果文件已暂存')
    }, { setBusy, reportError: (error, fallback) => feedback.report(error, fallback, { result_source_extension_invalid: 'path' }) })
  }
  const commit = async () => {
    if (!activeRun || activeRun.status !== 'staged' || !canWrite) return
    return runPageAction(onToast, '结果矩阵提交失败', () => api.commitResultMigration(token, activeRun.id), next => {
      setActiveRun(next)
      setRuns((current) => current.map((item) => (item.id === next.id ? next : item)))
      onToast('结果矩阵已原子提交')
    }, { setBusy })
  }
  const record = activeRun?.staging?.records?.[0]
  const counts = activeRun?.report?.counts
  const checks = activeRun?.report?.checks
  const issues = activeRun?.report?.issues ?? []
  const source = activeRun?.source_file
  const sourceDetails = [
    source?.size == null ? undefined : `${(source.size / 1024).toFixed(1)} KB`,
    activeRun?.parser?.encoding,
    activeRun?.parser?.endianness,
  ].filter(Boolean).join(' · ')
  const sourceContent = (
      <section className="surface migration-source-surface">
        <div className="surface-heading">
          <SectionHeading title={<>选择结果文件</>} />
          <div className="file-actions"> <div className="page-intro-actions file-actions">
          <OpenLegacyFile onBusyChange={setBusy} token={token} purpose="batch-results" label="批量迁移结果文件" multiple disabled={busy} onOpened={async result => {
        setBatchRunId(result.run_id)
        await load(); setActiveRun(await api.resultMigrationRun(token, result.run_id))
      }}/>
          <button type="button" className="secondary-button" onClick={() => void load()} disabled={busy}>
            <RefreshCw size={15} />
            刷新
          </button>
        </div> </div>
        </div>
        <FormFeedback feedback={feedback} />
        <LegacySourcePicker
          token={token}
          kind="result-migration"
          disabled={!canWrite || busy}
          selectedPath={path}
          onSelect={(source) => { feedback.clear(); setPath(source.path) }}
        />
        <div className="migration-path-form">
          <label className="field">
            <span>文件路径</span>
            <input
              {...feedback.field('path')}
              value={path}
              onChange={(event) => { feedback.clear(); setPath(event.target.value) }}
              placeholder="C:\\SpecDirect\\DATA\\result.pdt"
            />
          </label>
          <button className="primary-button" onClick={() => void stage()} disabled={!canWrite || busy || !path.trim()}>
            <Upload size={15} />
            暂存解析
          </button>
        </div>
        <div className="reader-status">
          <span className="status-dot online" />
          <div>
            <strong>{diagnostic?.message ?? '正在检查解析器'}</strong>
            <span>
              {diagnostic?.parser_version ?? 's09-result-1'} ·{' '}
              {diagnostic?.formats?.join(' / ').toUpperCase() ?? 'DAT / PDT'} · 小端序
            </span>
          </div>
        </div>
      </section>
  )
  const report = activeRun && (
        <section className="surface migration-report-surface" data-testid="result-migration-report">
          <div className="surface-heading">
            <div>
              <h2>
                迁移报告{' '}
                <span className={`migration-status ${activeRun.status}`}>
                  {activeRun.status === 'committed' ? '已提交' : activeRun.status === 'failed' ? '已回滚' : '待提交'}
                </span>
              </h2>
            </div>
            <CopyableCode value={activeRun.fingerprint} visibleLength={16} />
          </div>
          <div className="migration-count-grid spectrum-count-grid">
            <div>
              <span>格式</span>
              <strong>{activeRun.format.toUpperCase()}</strong>
              <small>严格旧版二进制布局</small>
            </div>
            <div>
              <span>样品 / 谱线</span>
              <strong>
                {counts?.samples ?? '—'} / {counts?.lines ?? '—'}
              </strong>
              <small>原始行列维度</small>
            </div>
            <div>
              <span>展开波段</span>
              <strong>{counts?.bands ?? '—'}</strong>
              <small>重复计数展开</small>
            </div>
            <div>
              <span>矩阵值</span>
              <strong>{counts?.matrix_values ?? '—'}</strong>
              <small>原始值未重算</small>
            </div>
          </div>
          <div className="migration-report-grid">
            <div>
              <h3>一致性检查</h3>
              {checks && Object.keys(checks).length > 0
                ? <MigrationCheckList checks={checks} status={activeRun.status} />
                : <p className="field-hint">此记录未保存检查明细。</p>}
            </div>
            <div>
              <h3>源文件与方法</h3>
              <div className="spectrum-fingerprint">
                <strong title={source?.name}>{source?.name ?? '未记录源文件名'}</strong>
                <code>{source?.sha256 ?? '—'}</code>
                <small>{sourceDetails || '—'}</small>
              </div>
              {record && (
                <div className="spectrum-layout-facts">
                  <span>测量时间</span>
                  <code>{record.measure_time}</code>
                  <span>方法引用</span>
                  <code>
                    {record.method_match_status}
                    {record.method_legacy_id === null ? '' : ` · legacy ${record.method_legacy_id}`}
                  </code>
                </div>
              )}
            </div>
          </div>
          {record && (
            <div className="spectrum-record-summary">
              <h3>矩阵摘要</h3>
              <div>
                <span>样品首项</span>
                <strong>{record.sample_names[0] ?? '—'}</strong>
                <span>样品末项</span>
                <strong>{record.sample_names[record.sample_names.length - 1] ?? '—'}</strong>
                <span>首个值</span>
                <strong>{String(record.matrix_samples[0]?.value ?? record.matrix_samples[0]?.peak ?? '—')}</strong>
                <span>末个值</span>
                <strong>
                  {String(
                    record.matrix_samples[record.matrix_samples.length - 1]?.value ??
                      record.matrix_samples[record.matrix_samples.length - 1]?.peak ??
                      '—'
                  )}
                </strong>
              </div>
            </div>
          )}
          {issues.length > 0 && (
            <div className="migration-issues">
              {issues.map((issue) => (
                <div key={issue.code}>
                  <AlertTriangle size={14} />
                  <span>
                    <strong>{issue.message}</strong>
                    <code>{issue.code}</code>
                  </span>
                </div>
              ))}
            </div>
          )}
          <div className="migration-commit-bar">
            <span>
              {activeRun.status === 'staged'
                ? '提交将把整份矩阵写入 SQLite 单事务。'
                : activeRun.status === 'committed'
                  ? '相同源 SHA-256 再次导入不会产生重复矩阵。'
                  : '提交已回滚，可重新暂存。'}
            </span>
            {activeRun.status === 'staged' && (
              <button className="primary-button" onClick={() => void commit()} disabled={!canWrite || busy}>
                <CheckCircle2 size={15} />
                原子提交
              </button>
            )}
          </div>
        </section>
  )
  const history = (
      <section className="surface migration-history-surface">
        <div className="surface-heading">
          <div>
            <h2>最近结果导入</h2>
          </div>
          <Archive size={17} />
        </div>
        {runs.length === 0 ? (
          <div className="method-empty compact">
            <Archive size={24} />
            <p>还没有结果迁移记录。</p>
          </div>
        ) : (
          <div className="migration-history-list">
            {runs.map((run) => (
              <button
                key={run.id}
              disabled={busy}
              onClick={async () => {
                if(busy)return
                return runPageAction(onToast, '无法读取迁移记录',
                  () => api.resultMigrationRun(token, run.id), setActiveRun, { setBusy })
              }}
                className={activeRun?.id === run.id ? 'active' : ''}
              >
                <span className={`migration-status ${run.status}`}>
                  {run.status === 'committed' ? '已提交' : run.status === 'failed' ? '已回滚' : '待提交'}
                </span>
                <div>
                  <strong title={run.source_file?.name}>{run.source_file?.name ?? '未记录源文件名'}</strong>
                  <small>
                    {formatDateTime(run.created_at)} · {run.format.toUpperCase()} · {run.report?.counts?.bands ?? '—'} 波段
                  </small>
                </div>
                <code title={run.fingerprint}>{run.fingerprint.slice(0, 12)}</code>
              </button>
            ))}
          </div>
        )}
      </section>
  )

  return (
    <div
      className="page-content migration-page result-migration-page refined-page remaining-page"
      data-testid="result-migration-page"
    >
      <MigrationLayout sourceTitle="选择结果文件" source={sourceContent} history={history} report={report}
        reportId={activeRun?.id} sourceName={source?.name}
        keepSourceOpen={Boolean(activeRun && batchRunId === activeRun.id)} />
    </div>
  )
}
