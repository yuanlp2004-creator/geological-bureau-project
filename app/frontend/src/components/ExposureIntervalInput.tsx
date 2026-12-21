import { useLayoutEffect, useRef, useState } from 'react'

type Props = {
  start: number
  end: number
  max: number
  recordId?: string | null
  disabled?: boolean
  onCommit: (start: number, end: number) => void
  restoreInvalidOnEnter?: boolean
  onReset?: () => void
}

export function ExposureIntervalInput({ start, end, max, recordId, disabled, onCommit, onReset, restoreInvalidOnEnter }: Props) {
  const input = useRef<HTMLInputElement>(null)
  const [draft, setDraft] = useState<string | null>(null)
  const [error, setError] = useState('')

  const clear = () => {
    setDraft(null)
    setError('')
    input.current?.setCustomValidity('')
  }
  useLayoutEffect(clear, [start, end, recordId])

  const commit = (showError = false) => {
    if (disabled || draft === null) return
    if (onReset && !draft.trim()) {
      clear()
      onReset()
      return
    }
    const match = draft.match(/^\s*(\d+)\s*[-–－]\s*(\d+)\s*$/)
    const nextStart = Number(match?.[1]), nextEnd = Number(match?.[2])
    if (!match || !Number.isSafeInteger(nextEnd) || nextStart < 1 || nextStart > nextEnd || nextEnd > max) {
      if (restoreInvalidOnEnter && showError) { clear(); return }
      const message = `请输入有效的曝光区间（例如 1-${max}）`
      setError(message)
      input.current?.setCustomValidity(message)
      if (showError) input.current?.reportValidity()
      return
    }
    clear()
    if (nextStart !== start || nextEnd !== end) onCommit(nextStart, nextEnd)
  }

  return <input ref={input} type="text" aria-label="曝光区间" data-observation-input="true"
    aria-invalid={Boolean(error)} title={error || (onReset ? '输入起止帧后按回车，清空后按回车恢复方法区间' : '输入起止帧，例如 1-20，按回车生效')}
    value={draft ?? `${start}-${end}`} disabled={disabled} onBlur={() => onReset ? clear() : commit()}
    onChange={event => {
      setDraft(event.currentTarget.value)
      setError('')
      event.currentTarget.setCustomValidity('')
    }}
    onKeyDown={event => {
      if (event.nativeEvent.isComposing) return
      if (event.key === 'Enter') { event.preventDefault(); commit(true) }
      if (event.key === 'Escape') { event.preventDefault(); clear() }
    }} />
}
