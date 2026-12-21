import { Activity, ClipboardList, Search, Trash2 } from 'lucide-react'
import { useRef, useState } from 'react'
import { SampleNumber } from '../../components/SampleCompensation'
import { SpectroscopyTaskDialog } from './SpectroscopyTaskDialog'
import type { SpectroscopyStatus } from './spectroscopyStatus'
import { taskPageSize, type HistoryPage } from './acquisitionHistory'

export { captureTaskPresentation } from './spectroscopyStatus'

type TaskRow = { id: number; name: string; status: string; badge?: SpectroscopyStatus; details: string; completed: boolean; notice?: string; openLabel?: string }

export function SpectroscopyTaskList({ title, tasks, busy, runningId, onChoose, onView, onDelete, history }: {
  title: string
  tasks: TaskRow[]
  busy: boolean
  runningId?: number
  onChoose: (id: number) => void
  onView?: (id: number) => void
  onDelete?: (id: number) => Promise<void>
  history?: HistoryPage & { load: (offset: number, search: string) => void }
}) {
  const [query, setQuery] = useState(history?.search ?? '')
  const table = useRef<HTMLDivElement>(null)
  const browse = (offset: number, search: string) => {
    if (!history || busy || runningId !== undefined || deleting) return
    history.load(offset, search)
    if (table.current) table.current.scrollTop = 0
  }
  const [deleteTarget, setDeleteTarget] = useState<TaskRow | null>(null)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const [deleting, setDeleting] = useState(false)
  const pending = useRef(false)
  const confirmDelete = async () => {
    if (!deleteTarget || !onDelete || busy || runningId !== undefined || pending.current) return
    pending.current = true
    setDeleting(true)
    setDeleteError(null)
    try {
      await onDelete(deleteTarget.id)
      setDeleteTarget(null)
    } catch (error) {
      setDeleteError(error instanceof Error ? error.message : '删除摄谱任务失败')
    } finally {
      pending.current = false
      setDeleting(false)
    }
  }
  return <section className="surface spectroscopy-task-list" aria-label={`${title}任务列表`}>
    <div className="surface-heading"><h2>{title}任务 <span className="count-badge">{history && (history.offset || history.more)
      ? `${history.offset + 1}–${history.offset + tasks.length}` : tasks.length}</span></h2>
      {history ? <form role="search" className="capture-history" onSubmit={event => { event.preventDefault(); browse(0, query.trim()) }}>
        <input type="search" aria-label="查找摄谱任务" placeholder="任务名称或样号" maxLength={120} value={query}
          onChange={event => { setQuery(event.target.value); if (!event.target.value && history.search) browse(0, '') }} />
        <button className="secondary-button" disabled={busy || deleting}><Search size={15} aria-hidden="true" />查找</button>
        {(history.offset > 0 || history.more) && <>
          <button type="button" className="secondary-button" disabled={busy || deleting || !history.offset}
            onClick={() => browse(history.offset - taskPageSize, history.search)}>上一页</button>
          <span>第 {1 + history.offset / taskPageSize} 页</span>
          <button type="button" className="secondary-button" disabled={busy || deleting || !history.more}
            onClick={() => browse(history.offset + taskPageSize, history.search)}>下一页</button>
        </>}
      </form> : <Activity size={17} />}</div>
    {tasks.length ? <div className="spectroscopy-task-table-wrap" ref={table}><table className={`data-table spectroscopy-task-table${onDelete ? ' has-delete' : ''}`}>
      <colgroup><col className="task-name-column" /><col className="task-status-column" /><col /><col className="task-action-column" /></colgroup>
      <thead><tr><th scope="col">任务名称</th><th scope="col">状态</th><th scope="col">任务信息</th>
        <th scope="col"><span className="spectroscopy-task-actions"><span>操作</span></span></th></tr></thead>
      <tbody>{tasks.map(task => <tr key={task.id} data-task-id={task.id}>
        <td>{task.name}</td><td>{task.badge
          ? <span className={`task-status-badge ${task.badge.tone}`} title={task.badge.detail}>{task.badge.label}</span>
          : task.status}</td><td><SampleNumber notice={task.notice}>{task.details}</SampleNumber></td>
        <td><div className="spectroscopy-task-actions">
          <button type="button" className={`secondary-button task-open${task.completed && !task.openLabel ? ' task-view' : ''}`} disabled={busy || (runningId !== undefined && runningId !== task.id)}
            onClick={() => (task.completed && !task.openLabel && onView ? onView : onChoose)(task.id)}>{task.openLabel ?? (task.completed ? '查看谱图' : '进入摄谱')}</button>
          {onDelete && <button type="button" className="icon-button task-delete"
            aria-label={`删除任务：${task.name}`} title="删除任务" disabled={busy || runningId !== undefined}
            onClick={() => { setDeleteError(null); setDeleteTarget(task) }}><Trash2 size={16} /></button>}
        </div></td>
      </tr>)}</tbody>
    </table></div> : <div className="empty-state task-list-empty">
      {history?.search ? <Search size={26} aria-hidden="true" /> : <ClipboardList size={26} aria-hidden="true" />}
      <strong>{history?.search ? '未找到匹配的任务' : `暂无${title}任务`}</strong>
      <span>{history?.search ? '更换关键词或清空搜索框后再试。' : '点击右上角「新建任务」开始。'}</span>
    </div>}
    {onDelete && <SpectroscopyTaskDialog width={460} open={deleteTarget !== null} title={`删除${title}任务`} busy={deleting}
      error={deleteError} onCancel={() => setDeleteTarget(null)} actions={
        <button type="button" className="primary-button task-confirm-delete" disabled={busy || deleting || runningId !== undefined}
          onClick={() => void confirmDelete()}>确认删除</button>
      }>
      <Trash2 className="task-delete-symbol" aria-hidden="true" />
      <p className="task-delete-question">确定删除任务「<strong>{deleteTarget?.name}</strong>」吗？</p>
      <p className="task-delete-note">已保存的原始采集帧将保留供审计。</p>
    </SpectroscopyTaskDialog>}
  </section>
}
