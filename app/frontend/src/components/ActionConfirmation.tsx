import { createContext, useCallback, useContext, useId, useLayoutEffect, useRef, useState } from 'react'
import { AlertTriangle, X } from 'lucide-react'

type Confirmation = {
  title: string
  message: string
  confirmLabel: string
  cancelLabel?: string | null
}
type ConfirmAction = (options: Confirmation) => Promise<boolean>

export const ConfirmationContext = createContext<ConfirmAction | null>(null)

export function useConfirmation() {
  const confirm = useContext(ConfirmationContext)
  if (!confirm) throw new Error('操作确认需要在工作区内打开')
  return confirm
}

export function useConfirmationHost() {
  const [options, setOptions] = useState<Confirmation | null>(null)
  const pending = useRef<((confirmed: boolean) => void) | null>(null)

  const confirm = useCallback<ConfirmAction>(next => new Promise(resolve => {
    if (pending.current) {
      resolve(false)
      return
    }
    pending.current = resolve
    setOptions(next)
  }), [])

  const answer = useCallback((confirmed: boolean) => {
    const resolve = pending.current
    pending.current = null
    setOptions(null)
    resolve?.(confirmed)
  }, [])

  useLayoutEffect(() => () => {
    pending.current?.(false)
    pending.current = null
  }, [])

  return { confirm, options, answer }
}

export function ActionConfirmation({ options, onAnswer }: {
  options: Confirmation
  onAnswer: (confirmed: boolean) => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const firstAction = useRef<HTMLButtonElement>(null)
  const titleId = useId()
  const messageId = useId()

  useLayoutEffect(() => {
    const element = dialog.current
    element?.showModal()
    firstAction.current?.focus()
    return () => { element?.close() }
  }, [])

  return <dialog ref={dialog} className="action-confirmation" role="alertdialog"
    aria-labelledby={titleId} aria-describedby={messageId}
    onKeyDown={event => { if (event.key === 'Escape') event.stopPropagation() }}
    onCancel={event => { event.preventDefault(); onAnswer(false) }}>
    <header>
      <h2 id={titleId}><AlertTriangle size={18} aria-hidden="true" />{options.title}</h2>
      <button type="button" className="icon-button" aria-label="关闭确认" title="关闭确认" onClick={() => onAnswer(false)}>
        <X size={15} aria-hidden="true" />
      </button>
    </header>
    <p id={messageId}>{options.message}</p>
    <footer>
      {options.cancelLabel !== null && <button ref={firstAction} type="button" className="secondary-button" onClick={() => onAnswer(false)}>
        {options.cancelLabel ?? '取消'}
      </button>}
      <button ref={options.cancelLabel === null ? firstAction : undefined} type="button" className="primary-button"
        onClick={() => onAnswer(true)}>{options.confirmLabel}</button>
    </footer>
  </dialog>
}
