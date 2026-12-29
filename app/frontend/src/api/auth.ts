import { request, type DeclaredFields } from './client'
import type * as Contract from './coreResponses.generated'

export type AuthUser = DeclaredFields<Contract.AuthIdentity> & { expires_at?: string | null }
export type ManagedUser = Omit<DeclaredFields<Contract.ListedUserResponse>, 'enabled'> & { enabled: boolean }
export type ManagedRole = DeclaredFields<Contract.ListedRoleResponse>

export const authApi = {
  authStatus: (signal?: AbortSignal) => request<Contract.AuthStatusResponse>('/api/v1/auth/status', { signal }),
  bootstrap: (username: string, password: string) =>
    request<Contract.BootstrapResponse>('/api/v1/auth/bootstrap', {
      method: 'POST',
      body: JSON.stringify({ username, password })
    }),
  login: (username: string, password: string, signal?: AbortSignal) =>
    request<Contract.AuthSessionResponse>('/api/v1/auth/login', {
      method: 'POST', signal,
      body: JSON.stringify({ username, password, remember_desktop: window.__TAURI__ ? true : undefined })
    }),
  resumeDesktop: (desktop_ticket: string, signal: AbortSignal) =>
    request<Contract.AuthSessionResponse>('/api/v1/auth/resume', {
      method: 'POST', signal,
      body: JSON.stringify({ desktop_ticket })
    }),
  me: (token: string, signal?: AbortSignal) =>
    request<Contract.CurrentUserResponse>('/api/v1/auth/me', { signal, headers: { Authorization: `Bearer ${token}` } }),
  logout: (token: string) =>
    request<void>('/api/v1/auth/logout', { method: 'POST', headers: { Authorization: `Bearer ${token}` } }),
  users: async (token: string): Promise<ManagedUser[]> => {
    const rows = await request<Contract.ListedUserResponse[]>('/api/v1/users', { headers: { Authorization: `Bearer ${token}` } })
    return rows.map(row => ({ ...row, enabled: Boolean(row.enabled) }))
  },
  createUser: (token: string, payload: { username: string; password: string; role_ids: [number] }) =>
    request<Contract.CreatedUserResponse>('/api/v1/users', {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    }),
  resetUserPassword: (token: string, userId: number, password: string) =>
    request<Contract.AccountUpdateResponse>(`/api/v1/users/${userId}/reset-password`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify({ password })
    }),
  updateUser: (token: string, userId: number, payload: { enabled?: boolean; role_ids?: number[] }) =>
    request<Contract.AccountUpdateResponse>(`/api/v1/users/${userId}`, {
      method: 'PATCH',
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify(payload)
    }),
  roles: (token: string) => request<ManagedRole[]>('/api/v1/roles', { headers: { Authorization: `Bearer ${token}` } })
}
