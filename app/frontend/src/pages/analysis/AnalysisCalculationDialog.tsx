import { useRef, useState, type FormEvent } from 'react'
import { ViewerDialog } from '../spectra/ViewerDialog'
import { SpectralNoticeList } from './AnalysisSpectralNotices'
import {
  initialIntensityOutputOptions, requestIntensityOutput, saveIntensityDefaults, saveIntensityFile,
  intensityFailure, intensityReceipt, outputUncertain, receiptMessage, useIntensityOperation,
  type IntensityOutputOptions,
} from './IntensityOutput'

const outputChoices = [
  ['print_intensity', '打印强度'],
  ['print_to_text', '打印到文本'],
  ['save_intensity', '保存强度'],
  ['save_positions', '保存校正波长'],
] as const

type Props = {
  token: string
  runId: number
  runName: string
  notices: string[]
  defaults?: IntensityOutputOptions
  canPrint: boolean
  canSaveMethod: boolean
  canExecute: boolean
  onDefaultsSaved: (options: IntensityOutputOptions) => void
  onConfirm: (message?: string) => void
  onClose: () => void
}

export function AnalysisCalculationDialog({
  token, runId, runName, notices, defaults = initialIntensityOutputOptions, canPrint, canSaveMethod, canExecute,
  onDefaultsSaved, onConfirm, onClose,
}: Props) {
  const [options, setOptions] = useState(() => ({
    ...defaults,
    print_intensity: defaults.print_intensity && canPrint,
    save_positions: defaults.save_positions && canSaveMethod,
  }))
  const [remember, setRemember] = useState(false)
  const { busy, isCurrent, runOperation } = useIntensityOperation(token, runId)
  const [error, setError] = useState('')
  const [outputReceived, setOutputReceived] = useState(false)
  const [outcomeUnknown, setOutcomeUnknown] = useState(false)
  const receipt = useRef<ReturnType<typeof intensityReceipt> | null>(null)

  const close = () => { if (!busy) onClose() }

  const submit = async () => {
    setError('')
    try {
      if (receipt.current === null && Object.values(options).some(Boolean)) {
        try {
          const result = await requestIntensityOutput(token, runId, options)
          if (!isCurrent()) return
          receipt.current = intensityReceipt(result, options)
          setOutputReceived(true)
        } catch (failure) {
          if (!isCurrent()) return
          if ((options.print_intensity || options.save_positions) && outputUncertain(failure)) {
            setOutcomeUnknown(true)
          }
          setError(intensityFailure(failure, options.print_intensity))
          return
        }
      }
      // Keep the receipt so retrying a file save does not print again or make another method draft.
      const output = receipt.current
      while (output?.files.length) {
        const path = await saveIntensityFile(output.files[0], isCurrent)
        if (!isCurrent()) return
        if (path) output.saved++
        else output.cancelled++
        output.files.shift()
      }
      if (remember && canExecute) {
        const saved = await saveIntensityDefaults(token, options)
        if (!isCurrent()) return
        onDefaultsSaved(saved)
      }
      if (isCurrent()) onConfirm(output ? receiptMessage(output) : undefined)
    } catch (failure) {
      if (!isCurrent()) return
      const message = failure instanceof Error ? failure.message : String(failure || '强度输出失败')
      setError([...(receipt.current?.notices ?? []), message].join('。'))
    }
  }

  const confirm = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!outcomeUnknown) void runOperation(submit)
  }

  return (
    <ViewerDialog title="分析计算" onClose={close} closeDisabled={busy}>
      <form className="analysis-calculation-confirmation" onSubmit={confirm} aria-busy={busy}>
        <p>「{runName}」测量已完成。</p>
        {notices.length > 0 && <section className="calculation-spectral-notices" aria-label="光谱提示">
          <strong>光谱提示 {notices.length} 条</strong>
          <SpectralNoticeList notices={notices} />
        </section>}
        <fieldset className="analysis-calculation-options" aria-label="强度输出" disabled={busy || outputReceived || outcomeUnknown}>
          {outputChoices.map(([key, label]) => (
            <label key={key} className="checkbox-row" title={key === 'save_intensity' ? '保存为新版 .pdt 文件，需配合原数据库打开' : undefined}>
              <input
                type="checkbox" checked={options[key]}
                disabled={(key === 'print_intensity' && !canPrint) || (key === 'save_positions' && !canSaveMethod)}
                onChange={event => setOptions({ ...options, [key]: event.target.checked })}
              />
              {label}
            </label>
          ))}
        </fieldset>
        {error && <p className="auth-error" role="alert">{error}</p>}
        <div className="analysis-calculation-footer">
          <label className="checkbox-row">
            <input type="checkbox" checked={remember} disabled={busy || !canExecute || outcomeUnknown}
              onChange={event => setRemember(event.target.checked)} />
            默认
          </label>
          <div className="viewer-dialog-actions">
            <button type="button" className="secondary-button" disabled={busy} onClick={close}>取消</button>
            <button type="submit" className="primary-button" disabled={busy || outcomeUnknown} autoFocus>
              {busy ? '正在处理…' : '确定'}
            </button>
          </div>
        </div>
      </form>
    </ViewerDialog>
  )
}
