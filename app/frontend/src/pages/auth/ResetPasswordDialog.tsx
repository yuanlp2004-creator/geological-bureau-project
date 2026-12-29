import { useId, useLayoutEffect, useRef, useState, type FormEvent } from 'react'
import { KeyRound, X } from 'lucide-react'
import { api, type ManagedUser } from '../../api'
import { FormFeedback, useFormFeedback } from '../../components/FormFeedback'

export function ResetPasswordDialog({ token, account, isCurrent, switchBlockedReason, onClose, onSaved }: {
  token: string
  account: ManagedUser
  isCurrent: boolean
  switchBlockedReason: () => string | null
  onClose: () => void
  onSaved: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const password = useRef<HTMLInputElement>(null)
  const confirm = useRef<HTMLInputElement>(null)
  const [saving, setSaving] = useState(false)
  const feedback = useFormFeedback()
  const description = useId()
  const formId = useId()

  useLayoutEffect(() => {
    const element = dialog.current
    element?.showModal()
    password.current?.focus()
    return () => element?.close()
  }, [])

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (saving || !password.current || !confirm.current) return
    const next = password.current.value
    if (next !== confirm.current.value) {
      feedback.show('两次输入的密码不一致', ['confirm'])
      confirm.current.select()
      return
    }
    const blocked = switchBlockedReason()
    if (blocked) {
      feedback.show(blocked)
      return
    }
    setSaving(true)
    try {
      await api.resetUserPassword(token, account.id, next)
    } catch (error) {
      setSaving(false)
      feedback.report(error, '重置密码失败')
      return
    }
    onSaved()
  }

  return <dialog ref={dialog} className="action-confirmation user-password-dialog"
    aria-label="重置密码" aria-describedby={description}
    onCancel={event => { event.preventDefault(); if (!saving) onClose() }}>
    <header>
      <h2><KeyRound size={18} aria-hidden="true" />重置密码</h2>
      <button type="button" className="icon-button" aria-label="关闭" disabled={saving} onClick={onClose}>
        <X size={15} aria-hidden="true" />
      </button>
    </header>
    <p id={description}>账户 <strong>{account.username}</strong>　{isCurrent
      ? '这是你的当前账户。重置后请重新登录。'
      : account.enabled ? '重置后，该用户需用新密码重新登录。' : '重置密码后，该账户仍处于停用状态。'}</p>
    <form id={formId} onChangeCapture={feedback.clear} onSubmit={submit}>
      <label className="field">
        <span>新密码</span>
        <input ref={password} {...feedback.field('password')} type="password" autoComplete="new-password"
          placeholder="至少 8 个字符" minLength={8} maxLength={200} required disabled={saving} />
      </label>
      <label className="field">
        <span>确认新密码</span>
        <input ref={confirm} {...feedback.field('confirm')} type="password" autoComplete="new-password"
          placeholder="再次输入新密码" minLength={8} maxLength={200} required disabled={saving} />
      </label>
      <FormFeedback feedback={feedback} />
    </form>
    <footer>
      <button type="button" className="secondary-button" disabled={saving} onClick={onClose}>取消</button>
      <button type="submit" form={formId} className="primary-button" disabled={saving}>
        {saving ? '重置中…' : '确认重置'}
      </button>
    </footer>
  </dialog>
}
