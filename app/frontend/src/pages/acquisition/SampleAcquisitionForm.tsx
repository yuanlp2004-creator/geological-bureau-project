import { useState, type Dispatch, type FormEvent, type SetStateAction } from 'react'
import type { FeedbackField } from '../../components/FormFeedback'

export type SampleAcquisitionFormProps = {
  canWrite: boolean
  busy: boolean
  taskName: string
  setTaskName: Dispatch<SetStateAction<string>>
  create: (event: FormEvent) => Promise<void>
  formId?: string
  hideSubmit?: boolean
  errorField?: FeedbackField
  temporary: boolean
  onTemporary: (temporary: boolean) => void
}

export function SampleAcquisitionForm(props: SampleAcquisitionFormProps) {
  const [policy, setPolicy] = useState('stop')
  return <form id={props.formId} className="acquisition-form sample-number-form" onSubmit={props.create}>
    <label className="field">
      <span>样品摄谱编号</span>
      <input {...props.errorField?.('name')} autoFocus required maxLength={120} value={props.taskName}
        onChange={event => props.setTaskName(event.target.value)} disabled={!props.canWrite || props.busy} />
    </label>
    <label className="field">
      <span>样号来源</span>
      <select name="naming_mode" value={props.temporary ? 'post' : 'pre_recorded'}
        onChange={event => props.onTemporary(event.target.value === 'post')} disabled={!props.canWrite || props.busy}>
        <option value="pre_recorded">预录样号表</option>
        <option value="post">临时摄谱（采后补录）</option>
      </select>
    </label>
    <label className="field">
      <span>异常处置</span>
      <select {...props.errorField?.('anomaly_policy')} name="anomaly_policy" value={policy} onChange={event => setPolicy(event.target.value)}
        disabled={!props.canWrite || props.busy}>
        <option value="stop">重采耗尽后安全停机</option>
        <option value="manual">重采耗尽后等待人工接管</option>
        <option value="warn">仅告警</option>
      </select>
    </label>
    <label className="field">
      <span>自动重采次数</span>
      <select {...props.errorField?.('retry_limit')} key={policy === 'warn' ? 'warn' : 'retry'} name="retry_limit" defaultValue={policy === 'warn' ? '0' : '1'}
        disabled={policy === 'warn' || !props.canWrite || props.busy}>
        {[0, 1, 2, 3, 4, 5].map(count => <option key={count} value={count}>{count}</option>)}
      </select>
    </label>
    <p className="field-hint">{policy === 'manual' ? '重采耗尽后，核对谱图并填写原因，才能接受完整的采集数据。'
      : policy === 'warn' ? '发生监测异常时保留告警，完整采集的数据会继续保存。'
        : '重采耗尽后安全停机。需逐条核对旧方法的监测异常时，可选择等待人工接管。'}</p>
    {!props.hideSubmit && <button type="submit" disabled={!props.canWrite || props.busy || !props.taskName.trim()}>确定</button>}
  </form>
}
