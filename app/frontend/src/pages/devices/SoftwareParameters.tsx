import { useEffect, useId, useRef, useState } from 'react'
import { Save } from 'lucide-react'
import { api, type Settings } from '../../api'
import { NumericInput, reportInvalidNumericInput } from '../../components/NumericInput'
import { FormFeedback, useFormFeedback } from '../../components/FormFeedback'
import { SectionHeading } from '../../components/SectionHeading'
import { advanceParameterField } from './parameterFormKeyboard'

export function SoftwareParameters({ token, settings, canWrite, onSettingsChange, onToast }: {
  token: string; settings: Settings; canWrite: boolean; onSettingsChange: (value: Settings) => void
  onToast: (message: string) => void
}) {
  const [draft, setDraft] = useState(settings)
  const [busy, setBusy] = useState(false)
  const feedback = useFormFeedback()
  const dirty = useRef(false)
  const inFlight = useRef(false)
  const form = useRef<HTMLFormElement>(null)
  const formId = useId()
  useEffect(() => { if (!dirty.current) setDraft(settings) }, [settings])
  const change = (next: Settings) => { dirty.current = true; setDraft(next) }
  const save = async () => {
    if (!canWrite || inFlight.current) return
    if (!reportInvalidNumericInput(form.current)) return
    feedback.clear()
    inFlight.current = true; setBusy(true)
    try {
      const current = await api.settings(token)
      const saved = await api.saveSettings(token, { analysis: { ...current.analysis,
        dark_round_time_seconds: draft.analysis?.dark_round_time_seconds ?? 8,
        wait_time_ms: Math.round((draft.analysis?.wait_time_ms ?? 100) / 10) * 10, look_band: draft.analysis?.look_band ?? true,
        log_analysis: draft.analysis?.log_analysis ?? true } })
      dirty.current = false; setDraft(saved); onSettingsChange(saved); onToast('软件参数已保存')
    } catch (error) { feedback.report(error, '保存软件参数失败') }
    finally { inFlight.current = false; setBusy(false) }
  }
  return <form id={formId} ref={form} aria-labelledby={formId + '-title'} className="surface device-parameter-form software-parameter-form"
    onChangeCapture={feedback.clear} onKeyDownCapture={advanceParameterField} onSubmit={event => { event.preventDefault(); void save() }}>
    <div className="software-parameter-heading">
      <div id={formId + '-title'}><SectionHeading title="软件参数" /></div>
      <button type="submit" className="primary-button" disabled={!canWrite || busy}><Save size={15} />保存软件参数</button>
    </div>
    <FormFeedback feedback={feedback} />
    <fieldset className="software-analysis-parameters" aria-label="分析参数" disabled={!canWrite || busy}>
      <div className="software-display-options">
        <label className="checkbox-row"><input {...feedback.field('analysis.log_analysis')} type="checkbox" checked={draft.analysis?.log_analysis ?? true}
          onChange={event => change({ ...draft, analysis: { dark_round_time_seconds: 8, ...draft.analysis, log_analysis: event.target.checked } })} />显示测量信息</label>
        <label className="checkbox-row"><input {...feedback.field('analysis.look_band')} type="checkbox" checked={draft.analysis?.look_band ?? true}
          onChange={event => change({ ...draft, analysis: { dark_round_time_seconds: 8, ...draft.analysis, look_band: event.target.checked } })} />监控测量谱带</label>
      </div>
      <div className="software-timing-fields">
        <label className="field legacy-parameter-row"><span>暂停等待时间（ms）</span><NumericInput {...feedback.field('analysis.wait_time_ms')} min={0} max={5000} step={1} disabled={!(draft.analysis?.look_band ?? true)} value={draft.analysis?.wait_time_ms ?? 100}
          onValueChange={value => change({ ...draft, analysis: { dark_round_time_seconds: 8, ...draft.analysis, wait_time_ms: value } })} /></label>
        <label className="field legacy-parameter-row"><span>空白传输时间（秒）</span><NumericInput {...feedback.field('analysis.dark_round_time_seconds')} min={6} max={20} step={1} value={draft.analysis?.dark_round_time_seconds ?? 8}
          onValueChange={value => change({ ...draft, analysis: { ...draft.analysis, dark_round_time_seconds: value } })} /></label>
      </div>
    </fieldset>
  </form>
}
