import { SectionHeading } from '../../components/SectionHeading'
import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { Check, KeyRound, LogOut, RefreshCw, ShieldCheck, UserPlus } from 'lucide-react'
import { ResetPasswordDialog } from './ResetPasswordDialog'
import { api, type AuthUser, type Capability, type ManagedRole, type ManagedUser } from '../../api'
import { desktopRoles, permissionGroupLabel, permissionLabel } from './rolePermissions'
import { FormFeedback, useFormFeedback } from '../../components/FormFeedback'

const builtinLabels: Record<string, { name: string; purpose: string }> = {
  system_administrator: { name: '系统管理员', purpose: '管理账户、系统设置、设备与全部业务功能。' },
  method_administrator: { name: '方法管理员', purpose: '管理方法、谱线、旧方法迁移与色散校准。' },
  analyst: { name: '分析员', purpose: '执行摄谱、分析、质控、数据后处理与报告。' },
  read_only_auditor: { name: '只读用户', purpose: '查阅和导出已有结果与谱图。' }
}
const roleLabel = (name: string) => builtinLabels[name]?.name ?? name

export function UsersPage({
  token,
  currentUser,
  onOwnPasswordReset,
  switchBlockedReason,
  onToast
}: {
  token: string
  currentUser: AuthUser
  onOwnPasswordReset: () => void
  switchBlockedReason: () => string | null
  onToast: (message: string) => void
}) {
  const [users, setUsers] = useState<ManagedUser[]>([])
  const [roles, setRoles] = useState<ManagedRole[]>([])
  const [loading, setLoading] = useState(false)
  const userFeedback = useFormFeedback()
  const [creatingUser, setCreatingUser] = useState(false)
  const [updatingUser, setUpdatingUser] = useState(false)
  const requestId = useRef(0)
  const writing = creatingUser || updatingUser
  const [showUserForm, setShowUserForm] = useState(false)
  const [resetTarget, setResetTarget] = useState<ManagedUser | null>(null)
  const userFormId = useId()
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [roleId, setRoleId] = useState<number>()
  const [capabilities, setCapabilities] = useState<Capability[]>([])
  const builtinRoles = roles.filter(role => role.built_in)
  const selectedRole = builtinRoles.find(role => roleId === undefined ? role.name === 'analyst' : role.id === roleId)
  const canWriteUsers = currentUser.permissions.includes('users.write')
  const canResetPassword = canWriteUsers && currentUser.roles.includes('system_administrator')

  const load = useCallback(async (saved?: string) => {
    const current = ++requestId.current
    setLoading(true)
    try {
      const [nextUsers, nextRoles, manifest] = await Promise.all([api.users(token), api.roles(token), api.capabilities()])
      if (current !== requestId.current) return
      setUsers(nextUsers)
      setRoles(desktopRoles(nextRoles, nextUsers))
      setCapabilities(manifest.capabilities)
      if (saved) onToast(saved)
    } catch (error) {
      if (current !== requestId.current) return
      onToast(saved ? `${saved}，但列表刷新失败，请重新刷新。` : error instanceof Error ? error.message : '无法读取用户和角色')
    } finally {
      if (current === requestId.current) setLoading(false)
    }
  }, [onToast, token])
  useEffect(() => {
    setCreatingUser(false)
    setUpdatingUser(false)
    void load()
    return () => { requestId.current++ }
  }, [load])

  const createUser = async (event: FormEvent) => {
    event.preventDefault()
    if (loading || writing || !selectedRole) return
    const current = ++requestId.current
    userFeedback.clear()
    setCreatingUser(true)
    try {
      await api.createUser(token, { username, password, role_ids: [selectedRole.id] })
      if (current !== requestId.current) return
      setUsername('')
      setPassword('')
      setCreatingUser(false)
      await load('用户已创建')
    } catch (error) {
      if (current !== requestId.current) return
      userFeedback.report(error, '创建用户失败', {
        'username is required': 'username', 'username already exists': 'username',
        'password must be at least 8 characters': 'password', 'duplicate role': 'role_ids', 'unknown role': 'role_ids',
      })
    } finally {
      if (current === requestId.current) setCreatingUser(false)
    }
  }
  const toggleUser = async (item: ManagedUser) => {
    if (writing) return
    const current = ++requestId.current
    setUpdatingUser(true)
    setLoading(false)
    try {
      await api.updateUser(token, item.id, { enabled: !item.enabled })
      if (current !== requestId.current) return
      setUsers(list => list.map(user => user.id === item.id ? { ...user, enabled: !item.enabled } : user))
      setUpdatingUser(false)
      await load('用户状态已更新')
    } catch (error) {
      if (current === requestId.current) onToast(error instanceof Error ? error.message : '更新用户失败')
    } finally {
      if (current === requestId.current) setUpdatingUser(false)
    }
  }

  return (
    <div className="page-content auth-page refined-page remaining-page">
      <div className="auth-grid">
        <section className="surface auth-section">
          <div className="surface-heading">
            <SectionHeading title={<> 账户列表  <span className="count-badge">{users.length}</span> </>} />
            <div className="file-actions"> <button className="secondary-button" onClick={() => void load()} disabled={loading || writing}>
          <RefreshCw size={16} className={loading ? 'spin' : ''} />
          {loading ? '刷新中…' : '刷新'}
        </button> {canWriteUsers && <button className="secondary-button" aria-expanded={showUserForm}
              aria-controls={userFormId} onClick={() => setShowUserForm((value) => !value)} disabled={loading}>
              <UserPlus size={15} />{showUserForm ? '收起创建用户' : '创建用户'}
            </button>}</div>
          </div>
          {canWriteUsers && <div id={userFormId} hidden={!showUserForm}>
              <form className="inline-form user-create-form" onChangeCapture={userFeedback.clear} onSubmit={createUser}>
                <FormFeedback feedback={userFeedback} />
                <label className="field">
                  <span>用户名</span>
                  <input {...userFeedback.field('username')} value={username} onChange={(event) => setUsername(event.target.value)} required disabled={creatingUser} />
                </label>
                <label className="field">
                  <span>初始密码</span>
                  <input
                    {...userFeedback.field('password')}
                    type="password"
                    minLength={8}
                    value={password}
                    onChange={(event) => setPassword(event.target.value)}
                    autoComplete="new-password"
                    required disabled={creatingUser}
                  />
                </label>
                <label className="field">
                  <span>角色</span>
                  <select {...userFeedback.field('role_ids')} aria-label="新用户角色" required
                    disabled={loading || creatingUser || !selectedRole} value={selectedRole?.id ?? ''}
                    onChange={(event) => setRoleId(Number(event.target.value))}>
                    {builtinRoles.map((role) => (
                      <option value={role.id} key={role.id}>
                        {roleLabel(role.name)}
                      </option>
                    ))}
                  </select>
                </label>
                <button className="primary-button" type="submit" disabled={loading || writing || !selectedRole}>
                  <UserPlus size={15} />
                  {creatingUser ? '创建中…' : '创建用户'}
                </button>
              </form>
          </div>}

          <div className="auth-table-wrap">
            <table className="auth-table">
              <thead>
                <tr>
                  <th>用户名</th>
                  <th>角色</th>
                  <th>状态</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {users.map((item) => (
                  <tr key={item.id}>
                    <td>
                      <strong>{item.username}</strong>
                      <small>{item.built_in && '内置管理员 · '}{item.username === currentUser.username ? '当前会话' : `ID ${item.id}`}</small>
                    </td>
                    <td>
                      {item.roles.length ? (
                        item.roles.map((role) => (
                          <span className="role-chip" key={role}>
                            {roleLabel(role)}
                          </span>
                        ))
                      ) : (
                        <span className="muted">未分配</span>
                      )}
                    </td>
                    <td>
                      <span className={`state-chip ${item.enabled ? 'enabled' : 'disabled'}`}>
                        {item.enabled ? '已启用' : '已停用'}
                      </span>
                    </td>
                    <td><div className="user-row-actions">
                      {canResetPassword && !item.built_in && (
                        <button type="button" className="secondary-button" disabled={loading || writing}
                          title={`重置 ${item.username} 的密码`} onClick={() => setResetTarget(item)}>
                          <KeyRound size={14} />重置密码
                        </button>
                      )}
                      {canWriteUsers && !item.built_in && item.id !== currentUser.id && (
                        <button
                          className="icon-button compact"
                          title={item.enabled ? '停用用户' : '启用用户'}
                          disabled={writing}
                          onClick={() => void toggleUser(item)}
                        >
                          {item.enabled ? <LogOut size={14} /> : <Check size={14} />}
                        </button>
                      )}
                    </div></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
        {resetTarget && <ResetPasswordDialog token={token} account={resetTarget}
          isCurrent={resetTarget.id === currentUser.id} switchBlockedReason={switchBlockedReason}
          onClose={() => setResetTarget(null)} onSaved={() => {
            setResetTarget(null)
            if (resetTarget.id === currentUser.id) onOwnPasswordReset()
            else onToast(`已重置“${resetTarget.username}”的密码`)
          }} />}
        <section className="surface auth-section">
          <div className="surface-heading">
            <h2><ShieldCheck size={17} /> 角色与权限</h2>
          </div>
          <div className="auth-role-list">
            {roles.map((role) => {
              const labels = [...new Set(role.permission_keys.map((key) => permissionGroupLabel(key, capabilities)))]
              return <article className="auth-role-card" key={role.id} data-role-name={role.name}>
                <div className="auth-role-title"><strong>{roleLabel(role.name)}</strong>
                  <small>{role.built_in ? '系统内置' : '历史角色'} · {role.permission_keys.length} 项权限</small></div>
                <p>{(role.built_in && builtinLabels[role.name]?.purpose) || role.description || '仅供已有账号使用。'}</p>
                <small className="auth-role-summary">{labels.slice(0, 4).join('、') || '无桌面权限'}
                  {labels.length > 4 ? ` 等 ${labels.length} 组` : ''}</small>
                <details className="auth-role-details"><summary>查看权限明细</summary>
                  <ul>{role.permission_keys.map((key) => <li key={key} title={key}>{permissionLabel(key, capabilities)}</li>)}</ul>
                  {!role.permission_keys.length && <p>此角色没有可用的桌面权限。</p>}
                </details>
              </article>
            })}
          </div>
        </section>
      </div>
    </div>
  )
}
