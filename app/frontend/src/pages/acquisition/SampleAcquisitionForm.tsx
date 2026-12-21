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
  const [policy, setPolicy] = useState('warn')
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
        <option value="warn">仅告警</option>
        <option value="stop">重采耗尽后安全停机</option>
        <option value="manual">重采耗尽后等待人工接管</option>
      </select>
    </label>
    <label className="field">
      <span>自动重采次数</span>
      <select {...props.errorField?.('retry_limit')} key={policy === 'warn' ? 'warn' : 'retry'} name="retry_limit" defaultValue="0"
        disabled={policy === 'warn' || !props.canWrite || props.busy}>
        {[0, 1, 2, 3, 4, 5].map(count => <option key={count} value={count}>{count}</option>)}
      </select>
    </label>
    <p className="field-hint">{policy === 'warn'
      ? '基线或峰位异常时仅告警，不自动重采。单次缺帧符合条件时按相邻帧补偿并标记。'
      : '次数为 0 时不自动重采。设置为 1 次或以上，发生异常时仪器可能自动再次激发。'}</p>
    {!props.hideSubmit && <button type="submit" disabled={!props.canWrite || props.busy || !props.taskName.trim()}>确定</button>}
  </form>
}
