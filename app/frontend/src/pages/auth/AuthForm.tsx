import { useEffect, useState, type FormEvent } from 'react'
import { KeyRound } from 'lucide-react'
import { AppIcon } from '../../components/AppIcon'
import { FormFeedback, useFormFeedback } from '../../components/FormFeedback'

export function AuthForm({
  mode,
  error,
  notice,
  initialUsername,
  onSubmit
}: {
  mode: 'login' | 'bootstrap'
  error: Error | string | null
  notice?: string
  initialUsername: string
  onSubmit: (username: string, password: string) => Promise<void>
}) {
  const [username, setUsername] = useState(initialUsername)
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const feedback = useFormFeedback()
  const { clear, report } = feedback
  const registering = mode === 'bootstrap'
  useEffect(() => {
    if (error) report(error, registering ? '注册管理员失败' : '登录失败', {
      'username is required': 'username', 'username already exists': 'username',
      'password must be at least 8 characters': 'password',
    })
    else clear()
  }, [error, registering, report, clear])
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    feedback.clear()
    if (submitting) return
    if (registering && password !== confirm) {
      feedback.show('两次输入的密码不一致', ['confirm'])
      return
    }
    setSubmitting(true)
    await onSubmit(username, password)
    setSubmitting(false)
  }
  return (
    <main className="auth-shell auth-entry">
      <section className="auth-panel auth-form-panel">
        <div className="auth-brand">
          <AppIcon className="brand-mark" />
          <div>
            <strong>GeoSpectrum</strong>
            <span>本地光谱分析工作台</span>
          </div>
        </div>
        <span className="section-kicker">{registering ? '首次初始化' : '本机账户登录'}</span>
        <h1>{registering ? '初始化本地管理员' : '登录工作台'}</h1>
        <p>{registering ? '创建首个系统管理员账户，密码只以 Argon2id 哈希保存。'
          : window.__TAURI__ ? '关闭软件后仍会保持登录。多人共用电脑时，交接前请点右上角“退出登录”。'
          : '使用本机账户进入分析工作台。'}</p>
        {initialUsername ? <p className="auth-reset-status" role="status">管理员密码已重置，请用新密码登录。</p>
          : notice && <p role="status">{notice}</p>}
        <form onSubmit={submit} onChangeCapture={feedback.clear} className="auth-form">
          <label className="field">
            <span>用户名</span>
            <input
              {...feedback.field('username')}
              autoFocus={!initialUsername}
              value={username}
              onChange={(event) => setUsername(event.target.value)}
              autoComplete="username"
              maxLength={100}
              required
            />
          </label>
          <label className="field">
            <span>密码</span>
            <input
              {...feedback.field('password')}
              type="password"
              autoFocus={!!initialUsername}
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              autoComplete={registering ? 'new-password' : 'current-password'}
              minLength={8}
              maxLength={200}
              required
            />
          </label>
          {registering && (
            <label className="field">
              <span>确认密码</span>
              <input
                {...feedback.field('confirm')}
                type="password"
                value={confirm}
                onChange={(event) => setConfirm(event.target.value)}
                autoComplete="new-password"
                minLength={8}
                maxLength={200}
                required
              />
            </label>
          )}
          <FormFeedback feedback={feedback} />
          <button className="primary-button auth-submit" disabled={submitting}>
            {submitting ? '处理中…' : registering ? '创建管理员' : '登录'}
            <KeyRound size={15} />
          </button>
        </form>
      </section>
    </main>
  )
}
