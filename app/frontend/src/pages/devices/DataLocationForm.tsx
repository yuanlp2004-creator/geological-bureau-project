import { useEffect, useId, useState } from 'react'
import { FolderOpen, Save } from 'lucide-react'
import { api } from '../../api'
import type { DataLocation, WorkDirectory } from '../../api/system'
import { openSampleDirectory, selectDataDirectory } from '../../platform/files'
import { FormFeedback, useFormFeedback } from '../../components/FormFeedback'
import { SectionHeading } from '../../components/SectionHeading'

type DirectoryProps = {
  token: string; canWrite: boolean; onToast: (message: string) => void
}

export function DataLocationForm({ token, canWrite, onToast }: DirectoryProps) {
  const title = useId()
  const feedback = useFormFeedback()
  const [location, setLocation] = useState<DataLocation>()
  const [work, setWork] = useState<WorkDirectory>()
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const [retry, setRetry] = useState(0)
  const update = (value: DataLocation) => {
    setLocation(value)
    setDraft(value.pending ?? value.current)
  }
  useEffect(() => {
    let active = true
    setLocation(undefined)
    setWork(undefined)
    setDraft('')
    feedback.clear()
    void Promise.all([api.dataLocation(token), api.workDirectory(token)]).then(([value, status]) => {
      if (active) { update(value); setWork(status) }
    }).catch(error => { if (active) feedback.report(error, '读取数据保存位置失败') })
    return () => { active = false }
  }, [token, retry])

  const disabled = busy || !canWrite || !location
  const desktop = !!window.__TAURI__?.core?.invoke
  const openSamples = async () => {
    setBusy(true)
    feedback.clear()
    try {
      await openSampleDirectory()
    } catch (error) { feedback.report(error, '无法打开样品文件夹，请检查数据盘和文件夹权限') }
    finally { setBusy(false) }
  }
  const retryFiles = async () => {
    if (disabled) return
    setBusy(true)
    feedback.clear()
    try {
      const next = await api.retryWorkFiles(token)
      setWork(next)
      onToast(next.failed_count ? `仍有 ${next.failed_count} 个文件保存失败` : '工作文件已重新保存')
    } catch (error) { feedback.report(error, '重新保存工作文件失败') }
    finally { setBusy(false) }
  }
  const browse = async () => {
    if (disabled) return
    setBusy(true)
    try {
      const folder = await selectDataDirectory()
      if (folder) { setDraft(folder); feedback.clear() }
    } catch (error) { feedback.report(error, '无法打开文件夹选择窗口') }
    finally { setBusy(false) }
  }
  const save = async (directory: string) => {
    if (disabled) return
    if (!directory) return feedback.show('请填写数据保存位置', ['directory'])
    setBusy(true)
    feedback.clear()
    try {
      const next = await api.saveDataLocation(token, directory)
      update(next)
      onToast(next.pending ? '下次正常启动时将迁移数据库和样品工作文件' : '已保留当前保存位置')
    } catch (error) { feedback.report(error, '保存位置失败', { data_location_invalid: 'directory' }) }
    finally { setBusy(false) }
  }
  return <form className="surface device-parameter-form data-location-form" aria-labelledby={title}
    onSubmit={event => { event.preventDefault(); void save(draft.trim()) }}>
    <div className="software-parameter-heading">
      <div id={title}><SectionHeading title="数据保存位置" /></div>
      <div className="data-location-actions">
        {desktop && <button type="button" className="secondary-button" disabled={busy || !work}
          title={work?.directory} onClick={() => void openSamples()}><FolderOpen size={15} />打开样品文件夹</button>}
        {location?.pending && <button type="button" className="secondary-button" disabled={disabled}
          onClick={() => void save(location.current)}>取消切换</button>}
        {!location && feedback.failure
          ? <button type="button" className="secondary-button" onClick={() => setRetry(value => value + 1)}>重新读取</button>
          : <button type="submit" className="primary-button" disabled={disabled || draft.trim() === (location?.pending ?? location?.current)}>
              <Save size={15} />保存位置</button>}
      </div>
    </div>
    <FormFeedback feedback={feedback} />
    <div className="data-location-row">
      <label htmlFor={title + '-directory'}>数据文件夹</label>
      <input {...feedback.field('directory')} id={title + '-directory'} value={draft} spellCheck={false}
        readOnly={!canWrite} disabled={busy || !location} title={draft} placeholder="请输入本机文件夹的完整路径"
        onChange={event => { setDraft(event.target.value); feedback.clear() }} />
      {desktop && <button type="button" className="secondary-button" disabled={disabled}
        onClick={() => void browse()}><FolderOpen size={15} />浏览</button>}
    </div>
    {location && <div className="data-location-note" role="status">
      {location.error && <div className="auth-error">{location.error}</div>}
      {work && work.failed_count > 0 && <div>有 {work.failed_count} 个样品工作文件保存失败。{canWrite &&
        <button type="button" className="secondary-button" disabled={disabled}
          onClick={() => void retryFiles()}>重新保存</button>}</div>}
      {work?.last_error && <div className="auth-error">{work.last_error}</div>}
      {(location.pending || draft !== location.current) && <div>当前使用　{location.current}</div>}
      {location.pending
        ? <div>下次正常启动时，数据库和样品工作文件将一起迁移到 <strong>{location.pending}</strong>。校验通过后切换，原件保留。</div>
        : '更换位置时请选择本机空文件夹。重启后，数据库和“样品工作文件”子文件夹将一起迁移，原件保留。'}
    </div>}
  </form>
}
