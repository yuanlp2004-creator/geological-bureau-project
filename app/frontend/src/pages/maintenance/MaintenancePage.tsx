import { runPageAction } from '../../layout/runPageAction'
import { useEffect, useRef, useState } from 'react'
import { DatabaseBackup, FolderOpen, RefreshCw } from 'lucide-react'
import { api, type MaintenanceStatus } from '../../api'
import { ApiError } from '../../api/client'
import { formatTime } from '../../components/dateFormat'
import { selectBackupDirectory } from '../../platform/files'
import { FormFeedback, useFormFeedback } from '../../components/FormFeedback'

export function MaintenancePage({ token, canWrite, onToast }: {
  token: string
  canWrite: boolean
  onToast: (message: string) => void
}) {
  const [status, setStatus] = useState<MaintenanceStatus | null>(null)
  const [directory, setDirectory] = useState('backups')
  const [busy, setBusy] = useState(false)
  const [refreshing, setRefreshing] = useState(true)
  const [choosingDirectory, setChoosingDirectory] = useState(false)
  const backupFeedback = useFormFeedback()
  const running = useRef(false)
  const loadSequence = useRef(0)
  const uncertainBackup = useRef(false)
  const directoryEdited = useRef(false)
  const load = async () => {
    const sequence = ++loadSequence.current
    setRefreshing(true)
    try {
      const next = await api.maintenanceStatus(token)
      if (sequence !== loadSequence.current) return
      setStatus(next)
      if (uncertainBackup.current) {
        uncertainBackup.current = false
        backupFeedback.clear()
      }
    } catch (error) {
      if (sequence !== loadSequence.current) return
      setStatus(null)
      onToast(error instanceof Error ? error.message : '无法读取维护状态')
    } finally {
      if (sequence === loadSequence.current) setRefreshing(false)
    }
  }
  useEffect(() => {
    void load()
    let current = true
    directoryEdited.current = false
    void api.settings(token)
      .then(settings => { if (current && !directoryEdited.current) setDirectory(settings.directories.backups) })
      .catch(error => { if (current) onToast(error instanceof Error ? error.message : '无法读取备份目录设置') })
    return () => { current = false; loadSequence.current++ }
  }, [token])
  const updateDirectory = (path: string) => {
    backupFeedback.clear()
    directoryEdited.current = true
    setDirectory(path)
  }
  const chooseDirectory = () => {
    return runPageAction(onToast, '无法打开目录选择', () => selectBackupDirectory(directory), path => {
      if (path !== null) updateDirectory(path)
    }, { setBusy: setChoosingDirectory })
  }
  const run = async (action: () => Promise<unknown>, message: string, reportError?: (error: unknown) => void) => {
    if (!canWrite || running.current) return
    running.current = true
    setBusy(true)
    try {
      await action()
      onToast(message)
      await load()
    } catch (error) {
      if (reportError) reportError(error)
      else onToast(error instanceof Error ? error.message : '维护操作失败')
    } finally {
      running.current = false
      setBusy(false)
    }
  }
  const backup = () => {
    uncertainBackup.current = false
    backupFeedback.clear()
    if (!directory.trim()) return backupFeedback.show('请选择备份目录', ['output_directory'])
    return run(() => api.createBackup(token, { output_directory: directory, retention_days: 30 }), '数据库备份及校验已完成',
      error => {
        uncertainBackup.current = error instanceof ApiError && error.code === 'request_outcome_unknown'
        backupFeedback.report(error, '数据库备份失败')
      })
  }
  const healthy = status?.integrity === 'ok' && status.foreign_key_errors === 0
  const unchecked = status?.integrity === 'unchecked'
  return (
    <div className="page-content maintenance-page maintenance-simple refined-page remaining-page" data-testid="maintenance-page">
      <section className="surface maintenance-basic">
        <div className="surface-heading">
          <h2>数据库维护</h2>
          <div className="maintenance-summary">
            <span className={`maintenance-health ${healthy ? 'ok' : status && !unchecked ? 'error' : 'pending'}`}>
              <span className="maintenance-health-dot" />
              {healthy ? '数据库正常' : unchecked ? '完整性未检查' : status ? '需要检查' : refreshing ? '读取中' : '状态未知'}
            </span>
            <button className="secondary-button" disabled={busy || refreshing} onClick={() => void load()}>
              <RefreshCw size={15} />刷新
            </button>
          </div>
        </div>
        <div className="maintenance-task">
          <div className="maintenance-task-content">
            <h3>备份数据库</h3>
            <p>保存当前数据库的完整副本，完成后自动校验。</p>
            <div className="maintenance-backup-directory">
              <label className="field">
                <span>备份目录</span>
                <input {...backupFeedback.field('output_directory')} value={directory} disabled={!canWrite || busy || choosingDirectory}
                  onChange={event => updateDirectory(event.target.value)} placeholder="例如 C:\GeoSpectrum\backups" />
              </label>
              <button className="icon-button" type="button" title="选择目录" aria-label="选择目录"
                disabled={!canWrite || busy || choosingDirectory} onClick={() => void chooseDirectory()}><FolderOpen size={16} /></button>
            </div>
            <FormFeedback feedback={backupFeedback} />
          </div>
          <button className="primary-button" disabled={!canWrite || busy || refreshing || choosingDirectory}
            onClick={() => void backup()}>
            <DatabaseBackup size={15} />创建备份
          </button>
        </div>
        <div className="maintenance-task">
          <div className="maintenance-task-content">
            <h3>整理数据库</h3>
            <p>回收删除数据留下的空闲空间；整理前请先创建备份。</p>
          </div>
          <button className="secondary-button" disabled={!canWrite || busy || refreshing}
            onClick={() => void run(() => api.maintenanceAction(token, 'reclaim'), '数据库整理已完成')}>
            整理数据库
          </button>
        </div>
        <div className="maintenance-task">
          <div className="maintenance-task-content">
            <h3>清理记录文件</h3>
            <p>清理30天前的历史日志，保留当前日志和审计记录。</p>
          </div>
          <button className="secondary-button" disabled={!canWrite || busy || refreshing}
            onClick={() => void run(() => api.maintenanceAction(token, 'logs/cleanup', { retention_days: 30 }), '过期历史日志已清理')}>清理记录文件</button>
        </div>
      </section>
      <section className="surface maintenance-table">
        <div className="surface-heading"><h2>备份记录</h2>{status && <span className="muted-label">{status.backups.length} 条</span>}</div>
        {!status ? (
          <div className="maintenance-empty compact"><strong>{refreshing ? '正在读取备份记录…' : '无法读取备份记录，请刷新重试'}</strong></div>
        ) : !status.backups.length ? (
          <div className="maintenance-empty compact"><DatabaseBackup size={22} /><strong>尚无备份记录</strong></div>
        ) : (
          <div className="maintenance-list">
            {status.backups.map(backup => (
              <div className="maintenance-row" key={backup.id}>
                <div><strong title={backup.backup_path}>{backup.backup_path}</strong><small>{formatTime(backup.created_at)} · {(backup.byte_length / 1024).toFixed(1)} KB</small></div>
                <span className="state-chip completed">{backup.status === 'completed' ? '已备份' : backup.status}</span>
                <button className="secondary-button compact-button" disabled={!canWrite || busy || refreshing}
                  onClick={() => void run(() => api.verifyBackup(token, backup.id), '备份校验通过')}>校验</button>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  )
}
