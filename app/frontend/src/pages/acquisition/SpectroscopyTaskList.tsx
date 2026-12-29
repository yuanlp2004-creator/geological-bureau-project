import { Activity, ArrowLeft, ClipboardList, ListOrdered, Search, Trash2 } from 'lucide-react'
import { useRef, useState } from 'react'
import type { AcquisitionTask } from '../../api'
import { repeatNotices, SampleNumber } from '../../components/SampleCompensation'
import { SpectroscopyTaskDialog } from './SpectroscopyTaskDialog'
import { captureTaskPresentation, resolveSpectroscopyStatus, type SpectroscopyStatus } from './spectroscopyStatus'
import { taskPageSize, type HistoryPage, type QueueScope } from './acquisitionHistory'

export { captureTaskPresentation } from './spectroscopyStatus'

type TaskRow = {
  id: number; name: string; status: string; badge?: SpectroscopyStatus; details: string
  completed: boolean; notice?: string; openLabel?: string
  members?: { id: number; name: string; count: number }
}

export function acquisitionTaskRow(item: AcquisitionTask, tasks: AcquisitionTask[], grouped: boolean, canResume: boolean): TaskRow {
  const sample = item.task_kind === 'sample'
  const repeats = `${item.completed_repeats}/${item.repeat_count} 重复`
  const name = item.sample_name || (sample ? '未命名样品' : '蒸发实验')
  const row: TaskRow = {
    id: item.id, name: item.name, notice: sample ? repeatNotices(item.samples) : undefined,
    ...captureTaskPresentation(item, `${name} · ${repeats}`, tasks),
    completed: item.capture_turns?.length ? item.capture_turns.every(turn => turn.status === 'completed') : item.status === 'completed',
    openLabel: sample && item.status === 'completed' ? '打开工作台'
      : sample && item.status === 'between_repeats' ? '继续摄谱' : undefined
  }
  const progress = sample && grouped ? item.queue_progress : undefined
  if (!progress || item.queue_id == null) return row
  if (progress.task_count > 1) {
    row.members = { id: item.queue_id, name: progress.queue_name, count: progress.task_count }
    row.name = progress.queue_name
  }
  const pending = progress.completed < progress.total && progress.resume_task_id === item.id
  const partial = item.status === 'between_repeats'
  const sampleInfo = partial ? `${name} · ${repeats}`
    : pending && progress.next_sample_name ? `待测 ${progress.next_sample_name}` : name
  row.details = `队列 ${progress.completed}/${progress.total} · ${sampleInfo}`
  if (row.members && item.name !== row.name) row.details += ` · 批次 ${item.name}`
  if (pending && (item.status === 'completed' || partial || item.status === 'draft' && progress.completed > 0)) {
    row.badge = resolveSpectroscopyStatus({ status: 'queue_pending' })
    row.openLabel = canResume ? '继续摄谱' : '打开工作台'
  }
  return row
}

export function SpectroscopyTaskList({ title, tasks, busy, runningId, onChoose, onView, onDelete, history }: {
  title: string
  tasks: TaskRow[]
  busy: boolean
  runningId?: number
  onChoose: (id: number) => void
  onView?: (id: number) => void
  onDelete?: (id: number) => Promise<void>
  history?: HistoryPage & { load: (offset: number, search: string, queue?: QueueScope) => void; loading: boolean; error: string | null }
}) {
  const [query, setQuery] = useState(history?.search ?? '')
  const table = useRef<HTMLDivElement>(null)
  const scope = history?.queue
  const browse = (offset: number, search: string, queue?: QueueScope) => {
    if (!history || busy || runningId !== undefined || deleting) return
    history.load(offset, search, queue)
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
    <div className="surface-heading">
      {scope && <button type="button" className="secondary-button" disabled={busy || deleting}
        onClick={() => browse(scope.returnOffset, scope.returnSearch)}><ArrowLeft size={15} />返回任务列表</button>}
      <h2>{scope?.name ?? `${title}任务`} {!history?.loading && !history?.error &&
        <span className="count-badge">{history && (history.offset || history.more) && tasks.length
          ? `${history.offset + 1}–${history.offset + tasks.length}` : tasks.length}</span>}</h2>
      {history ? <form role="search" className="capture-history" onSubmit={event => { event.preventDefault(); browse(0, query.trim(), history.queue) }}>
        <input type="search" aria-label="查找摄谱任务" placeholder="任务名称或样号" maxLength={120} value={query}
          onChange={event => { setQuery(event.target.value); if (!event.target.value && history.search) browse(0, '', history.queue) }} />
        <button className="secondary-button" disabled={busy || deleting}><Search size={15} aria-hidden="true" />查找</button>
        {(history.offset > 0 || history.more) && <>
          <button type="button" className="secondary-button" disabled={busy || deleting || !history.offset}
            onClick={() => browse(history.offset - taskPageSize, history.search, history.queue)}>上一页</button>
          <span>第 {1 + history.offset / taskPageSize} 页</span>
          <button type="button" className="secondary-button" disabled={busy || deleting || !history.more}
            onClick={() => browse(history.offset + taskPageSize, history.search, history.queue)}>下一页</button>
        </>}
      </form> : <Activity size={17} />}</div>
    {history?.loading ? <div className="empty-state task-list-empty" role="status">正在读取摄谱任务…</div>
      : history?.error ? <div className="empty-state task-list-empty" role="alert">
        <strong>读取摄谱任务失败</strong><span>{history.error}</span>
        <button className="secondary-button" type="button" disabled={busy}
          onClick={() => browse(history.offset, history.search, history.queue)}>重试</button>
      </div>
      : tasks.length ? <div className="spectroscopy-task-table-wrap" ref={table}><table className={`data-table spectroscopy-task-table${onDelete || tasks.some(t => t.members) ? ' has-delete' : ''}`}>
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
          {task.members && history ? <button type="button" className="icon-button task-members"
            aria-label={`查看队列任务：${task.members.name}`} title={`查看队列任务（${task.members.count} 条）`}
            disabled={busy || deleting || runningId !== undefined}
            onClick={() => task.members && browse(0, '', { id: task.members.id, name: task.members.name, returnOffset: history.offset, returnSearch: history.search })}>
            <ListOrdered size={17} /></button> : onDelete && <button type="button" className="icon-button task-delete"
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
      <p className="task-delete-note">已保存的原始采集帧将保留。</p>
    </SpectroscopyTaskDialog>}
  </section>
}
