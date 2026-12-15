import { useCallback, useEffect, useRef, useState } from 'react'

export type UpdateOffer = { version: string; notes: string; installed: boolean }
export type Updates = ReturnType<typeof useUpdates>
export type Progress = [number, number | null]

const interval = 6 * 60 * 60 * 1000

export function useUpdates(userId: number, active: boolean) {
  const key = `geospectrum:update-notifications:${userId}`
  const desktop = Boolean(window.__TAURI__?.core)
  const [enabled, setEnabled] = useState(() => {
    try { return localStorage.getItem(key) !== 'off' } catch { return false }
  })
  const [offer, setOffer] = useState<UpdateOffer | null>(null)
  const [opened, setOpened] = useState(false)
  const [checking, setChecking] = useState(false)
  const [message, setMessage] = useState('')
  const [storageError, setStorageError] = useState('')
  const generation = useRef(0)
  const lastCheck = useRef(0)

  const check = useCallback(async (manual = false) => {
    const invoke = window.__TAURI__?.core?.invoke
    if (!invoke) return
    const request = ++generation.current
    lastCheck.current = Date.now()
    setChecking(true)
    try {
      const latest = await invoke<UpdateOffer | null>('check_update')
      if (request !== generation.current) return
      setOffer(latest)
      setMessage(latest ? `可更新至 v${latest.version}` : '已是最新版本')
      if (latest && manual) setOpened(true)
    } catch (error) {
      if (request === generation.current) setMessage(String(error))
    } finally {
      if (request === generation.current) setChecking(false)
    }
  }, [])

  useEffect(() => {
    if (!active || !enabled || !desktop || opened) return
    const start = window.setTimeout(() => {
      if (Date.now() - lastCheck.current >= interval) void check()
    }, 600)
    const timer = window.setInterval(() => void check(), interval)
    return () => { window.clearTimeout(start); window.clearInterval(timer) }
  }, [active, enabled, desktop, opened, check])
  useEffect(() => () => { generation.current++ }, [])

  function toggle() {
    generation.current++
    lastCheck.current = 0
    setChecking(false)
    setOffer(null)
    setMessage('')
    setEnabled(!enabled)
    try {
      localStorage.setItem(key, enabled ? 'off' : 'on')
      setStorageError('')
    } catch {
      setStorageError('偏好未能保存，本次登录期间有效')
    }
  }

  return {
    enabled, desktop, toggle, checking, message, storageError, offer, opened,
    check: () => check(true),
    open: () => { generation.current++; setChecking(false); setOpened(true) },
    close: () => setOpened(false),
  }
}

export const stage = (version: string, id: string) =>
  window.__TAURI__!.core!.invoke<void>('stage_update', { version, id })
export const discard = (id: string) =>
  window.__TAURI__!.core!.invoke('discard_update', { id })
export const finish = (id: string, install: boolean, token: string) =>
  window.__TAURI__!.core!.invoke<string>('finish_update', { id, install, token: install ? token : '' })
