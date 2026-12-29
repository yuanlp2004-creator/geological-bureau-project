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
      <span>采集故障处置</span>
      <select {...props.errorField?.('anomaly_policy')} name="anomaly_policy" value={policy} onChange={event => setPolicy(event.target.value)}
        disabled={!props.canWrite || props.busy}>
        <option value="warn">报告故障，不自动重采</option>
        <option value="stop">达到重采上限后安全停机</option>
        <option value="manual">达到重采上限后等待人工接管</option>
      </select>
    </label>
    <label className="field">
      <span>故障自动重采次数</span>
      <select {...props.errorField?.('retry_limit')} key={policy === 'warn' ? 'warn' : 'retry'} name="retry_limit" defaultValue="0"
        disabled={policy === 'warn' || !props.canWrite || props.busy}>
        {[0, 1, 2, 3, 4, 5].map(count => <option key={count} value={count}>{count}</option>)}
      </select>
    </label>
    <p className="field-hint">基线和峰位异常在样品分析时提示，不会触发重采或停机。<br />
      {policy === 'warn'
        ? '符合条件的单次缺帧会补偿并标记。'
        : '仅部分故障可重采。重采会再次激发，设为 0 次则不自动重采。'}</p>
    {!props.hideSubmit && <button type="submit" disabled={!props.canWrite || props.busy || !props.taskName.trim()}>确定</button>}
  </form>
}
