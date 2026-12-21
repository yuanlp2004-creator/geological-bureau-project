import { useLayoutEffect, useRef, useState } from 'react'
import { CheckCircle2, FolderOpen, X } from 'lucide-react'
import { request, requestRaw } from '../api/client'
import { readCmtOpen, type CmtPreview, type LegacyOpened } from '../api/cmtOpening'

export type { LegacyOpened } from '../api/cmtOpening'
export type OpenPurpose = 'methods' | 'spectra' | 'analysis' | 'dispersion' | 'evaporation' | 'recalculate' | 'reports' | 'intensity' | 'edt-conversion' | 'full-time' | 'batch-methods' | 'batch-spectra' | 'batch-results'

type OpenLegacyFileProps = {
  token: string; purpose: OpenPurpose; label?: string; disabled?: boolean; multiple?: boolean
  onOpened: (result: LegacyOpened, path: string) => void | Promise<void>; onBusyChange?: (busy: boolean) => void
  onCmtPreview?: (preview: CmtPreview | null) => void
}

type OpenOptions = 'loading' | 'denied' | 'error' | string[]

function hasExtensions(option: unknown): option is { extensions: string[] } {
  if (!option || typeof option !== 'object' || !('extensions' in option)) return false
  const { extensions } = option
  return Array.isArray(extensions) && extensions.length > 0
    && extensions.every(ext => typeof ext === 'string' && ext.length > 0)
}

export function OpenLegacyFile(props: OpenLegacyFileProps) {
  return <LegacyFileControl key={JSON.stringify([props.token, props.purpose])} {...props} />
}

function LegacyFileControl({ token, purpose, label = '打开文件', disabled = false, multiple = false,
  onOpened, onBusyChange, onCmtPreview }: OpenLegacyFileProps) {
  const [progress, setProgress] = useState('')
  const [options, setOptions] = useState<OpenOptions>('loading')
  const [attempt, setAttempt] = useState(0)
  const [expanded, setExpanded] = useState(false)
  const [path, setPath] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [status, setStatus] = useState('')
  const releaseBusy = useRef<(() => void) | null>(null)
  const generation = useRef(0)
  useLayoutEffect(() => () => {
    generation.current++
    releaseBusy.current?.()
    releaseBusy.current = null
  }, [])
  useLayoutEffect(() => {
    const controller = new AbortController()
    void request<Record<string, unknown>>('/api/v1/legacy-migration/open-options', {
      headers: { Authorization: `Bearer ${token}` }, signal: controller.signal
    }).then(result => {
      if (controller.signal.aborted) return
      if (!result || typeof result !== 'object' || Array.isArray(result)
        || !Object.values(result).every(hasExtensions)) throw new Error()
      const option = result[purpose]
      setOptions(hasExtensions(option) ? option.extensions : 'denied')
    }).catch(() => {
      if (!controller.signal.aborted) setOptions('error')
    })
    return () => controller.abort()
  }, [token, purpose, attempt])

  const open = async (selectPaths: () => string[] | Promise<string[]>) => {
    if (!Array.isArray(options) || releaseBusy.current || disabled) return
    const current = generation.current
    releaseBusy.current = () => onBusyChange?.(false)
    setBusy(true)
    onBusyChange?.(true)
    setError('')
    let completed = 0
    let saved = 0
    try {
      const paths = await selectPaths()
      if (current !== generation.current || !paths.length) return
      setStatus('')
      for (const selected of paths) {
        if (current !== generation.current) return
        const stream = ((onCmtPreview && purpose === 'spectra') || purpose === 'analysis' || purpose === 'full-time') && /\.cmt$/i.test(selected)
        const response = await requestRaw('/api/v1/legacy-migration/open-file', {
          method: 'POST', timeoutMs: 300000,
          headers: { Authorization: `Bearer ${token}`, ...(stream && { Accept: purpose === 'spectra' ? 'application/x-ndjson' : 'application/x-ndjson; profile=header' }) },
          body: JSON.stringify({path: selected, purpose})
        })
        const result: LegacyOpened = stream ? await readCmtOpen(response, data => {
          if (current !== generation.current) return
          setExpanded(false)
          onCmtPreview?.(data)
        }, (name, band) => {
          if (current !== generation.current) return
          setExpanded(false)
          setProgress(`已读到首条样品 ${name || '谱带 ' + band}，正在校验完整文件…`)
        }) : await response.json()
        if (current !== generation.current) return
        try {
          const end = Math.max(selected.lastIndexOf('/'), selected.lastIndexOf('\\'))
          if (end >= 0) localStorage.setItem('geospectrum.last-open-directory', selected.slice(0, end + 1))
        } catch { /* optional browser preference */ }
        setProgress('')
        saved++
        await onOpened(result, selected)
        completed++
        if (current === generation.current) setStatus(`${completed} 个文件已打开并保存${result.reused ? '（复用已有记录）' : ''}`)
      }
      if (current === generation.current) { setExpanded(false); setPath('') }
    } catch (failure) {
      if (current === generation.current) onCmtPreview?.(null)
      if (current === generation.current) setError(`${saved ? `已保存 ${saved} 个文件；后续处理未完成：` : ''}${typeof failure === 'string' ? failure : failure instanceof Error ? failure.message : '打开失败'}`)
    } finally {
      if (current === generation.current) {
        const finish = releaseBusy.current
        releaseBusy.current = null
        setProgress('')
        setBusy(false)
        finish?.()
      }
    }
  }
  const choose = () => {
    if (!Array.isArray(options) || releaseBusy.current || disabled) return
    const invoke = window.__TAURI__?.core?.invoke
    if (!invoke) {
      try { if (!path) setPath(localStorage.getItem('geospectrum.last-open-directory') ?? '') } catch { /* optional browser preference */ }
      setExpanded(true); return
    }
    void open(() => invoke<string[]>('select_legacy_files', { extensions: options, multiple }))
  }
  if (options === 'denied' || (options === 'loading' && attempt === 0)) return null
  if (options === 'loading') return <small role="status">正在读取文件打开选项…</small>
  if (options === 'error') return <div className="open-legacy-file" data-purpose={purpose}>
    <small className="auth-error" role="alert">无法读取文件打开选项。</small>
    <button type="button" className="secondary-button" onClick={() => {
      setOptions('loading')
      setAttempt(current => current + 1)
    }}>重试读取文件选项</button>
  </div>
  return <div className="open-legacy-file" data-purpose={purpose}>
    <button type="button" className="secondary-button" aria-expanded={expanded} disabled={disabled || busy} onClick={choose}><FolderOpen size={15}/>{busy ? '正在打开…' : label}</button>
    {(expanded || error) && <div className="legacy-open-panel">
      <div className="legacy-open-heading"><strong>{label}</strong><button type="button" className="icon-button" aria-label="关闭文件打开面板" onClick={() => {setExpanded(false);setError('')}}><X size={14}/></button></div>
    {expanded && <div className="legacy-open-path">
      <label className="field"><span>{multiple ? '文件路径（每行一个）' : '文件路径'} · {options.map(ext => `.${ext}`).join(' / ')}</span>
        <textarea aria-label={`${label}路径`} rows={multiple ? 3 : 1} value={path} disabled={busy} onChange={event => setPath(event.target.value)}/></label>
      <button type="button" className="primary-button" disabled={disabled || busy || !path.trim()}
        onClick={() => void open(() => multiple ? path.split(/\r?\n/).map(value => value.trim()).filter(Boolean) : [path.trim()])}>打开并保存</button>
    </div>}
    {error && <p className="auth-error" role="alert">{error}</p>}
    </div>}
    {progress && <small role="status" className="legacy-open-panel file-open-progress" title={progress}>{progress}</small>}
    {status && !progress && <small role="status" className="file-open-status" title={status}><CheckCircle2 size={14}/><span>{status}</span></small>}
  </div>
}
