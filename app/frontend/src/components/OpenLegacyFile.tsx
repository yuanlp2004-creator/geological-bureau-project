import { useLayoutEffect, useRef, useState } from 'react'
import { CheckCircle2, FolderOpen, X } from 'lucide-react'
import { combineSamples, type OpenedOutput, type OpenedSamples } from '../api/workFiles'
export type { OpenedOutput, OpenedSamples } from '../api/workFiles'
import { systemApi } from '../api/system'
import { request, requestRaw } from '../api/client'
import { readCmtOpen, type CmtPreview, type LegacyOpened } from '../api/cmtOpening'

export type { LegacyOpened } from '../api/cmtOpening'
export type OpenedMethods = { method_ids: number[]; reused: boolean; created_count?: number; warning?: string }
type OpenedSpectralTask = {
  kind: 'dispersion' | 'evaporation'; task_id: number; record_id: string; file_group: string
}
export type OpenPurpose = 'methods' | 'spectra' | 'analysis' | 'dispersion' | 'evaporation' | 'recalculate' | 'reports' | 'intensity' | 'edt-conversion' | 'full-time' | 'batch-methods' | 'batch-spectra' | 'batch-results'

type OpenLegacyFileProps = {
  onMethods?: (result: OpenedMethods) => Promise<void> | void
  onSpectral?: (result: OpenedSpectralTask) => Promise<void> | void
  onSamples?: (result: OpenedSamples) => Promise<void>
  onSample?: (result: OpenedSamples) => Promise<void> | void
  onOutput?: (result: OpenedOutput) => Promise<void | false>
  token: string; purpose: OpenPurpose; label?: string; disabled?: boolean; multiple?: boolean
  onOpened: (result: LegacyOpened, path: string) => void | Promise<void>; onBusyChange?: (busy: boolean) => void
  onCmtPreview?: (preview: CmtPreview | null) => void
}

type OpenOptions = 'loading' | 'denied' | 'error' | string[]
type OpenedFile = OpenedSamples | OpenedOutput | OpenedMethods | OpenedSpectralTask | { legacy: true }

const workTypes: Partial<Record<OpenPurpose, string[]>> = {
  analysis: ['cdt', 'cmt', 'gsamp'],
  methods: ['mtd'],
  spectra: ['cdt', 'cmt', 'edt', 'wdt', 'gsamp'],
  evaporation: ['edt'],
  'edt-conversion': ['edt'],
  dispersion: ['wdt'],
  'full-time': ['cmt', 'gsamp'],
  reports: ['dat', 'gres'],
  intensity: ['pdt', 'gint', 'json'],
  recalculate: ['pdt', 'gint', 'json'],
}
const noExtensions: string[] = []

function hasExtensions(option: unknown): option is { extensions: string[] } {
  if (!option || typeof option !== 'object' || !('extensions' in option)) return false
  const { extensions } = option
  return Array.isArray(extensions) && extensions.length > 0
    && extensions.every(ext => typeof ext === 'string' && ext.length > 0)
}

export function OpenLegacyFile(props: OpenLegacyFileProps) {
  return <LegacyFileControl key={JSON.stringify([props.token, props.purpose])} {...props} />
}

function LegacyFileControl({ token, purpose, label = '打开文件', disabled = false, multiple: allowMultiple = false,
  onOpened, onBusyChange, onCmtPreview, onSamples, onSample, onOutput, onMethods, onSpectral }: OpenLegacyFileProps) {
  const multiple = allowMultiple || !!onSamples
  const workExtensions = workTypes[purpose] ?? noExtensions
  // Viewing spectra and exporting full-time data still require the original file-open permission.
  const standalone = onSamples || onOutput ? workExtensions : noExtensions
  const available = onSample || onMethods || onSpectral ? workExtensions : standalone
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
      const extensions = hasExtensions(option) ? [...new Set([...available, ...option.extensions])] : standalone
      setOptions(extensions.length ? extensions : 'denied')
    }).catch(() => {
      if (!controller.signal.aborted) setOptions(standalone.length ? standalone : 'error')
    })
    return () => controller.abort()
  }, [token, purpose, attempt, available, standalone])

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
      if (onSamples && paths.length > 200) throw new Error('每批最多打开 200 个样品文件')
      const samples: OpenedSamples[] = []
      for (const selected of paths) {
        if (current !== generation.current) return
        const extension = selected.split('.').pop()?.toLowerCase() ?? ''
        if (workExtensions.length && !options.includes(extension)) {
          throw new Error(`请选择支持的文件类型（${options.map(ext => '.' + ext).join(' / ')}）`)
        }
        if (workExtensions.includes(extension)) {
          if (paths.length > 1) setProgress(`正在校验样品文件 ${samples.length + 1} / ${paths.length}`)
          const data = await request<OpenedFile>('/api/v1/settings/open-work-file', {
            method: 'POST', timeoutMs: 300000, headers: { Authorization: `Bearer ${token}` },
            body: JSON.stringify({ path: selected, purpose })
          })
          if (current !== generation.current) return
          if (!data || typeof data !== 'object') throw new Error('无法确认文件类型')
          if ('legacy' in data) {
            // A failed work-file validation must never start a legacy migration.
            if (data.legacy !== true || Object.keys(data).length !== 1 || !['cdt', 'cmt', 'pdt', 'dat', 'mtd', 'wdt', 'edt'].includes(extension)) {
              throw new Error('无法确认文件类型')
            }
            if (paths.length > 1) throw new Error('多选仅支持同一方法版本的新版样品文件，旧版文件请逐个打开')
          } else {
            if ('kind' in data && onSpectral) {
              await onSpectral(data)
            } else if ('method_ids' in data && onMethods) {
              await onMethods(data)
            } else if ('sample_ids' in data && onSamples) {
              samples.push(data)
              if (samples.length < paths.length) continue
              await onSamples(combineSamples(samples))
            } else if ('sample_ids' in data && onSample) {
              await onSample(data)
            } else if ('source_id' in data && onOutput) {
              if (await onOutput(data) === false) return
            } else throw new Error('此处无法打开该工作文件')
            if (current === generation.current) setStatus('已打开工作文件')
            continue
          }
        }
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
  const choose = async () => {
    if (!Array.isArray(options) || releaseBusy.current || disabled) return
    const invoke = window.__TAURI__?.core?.invoke
    if (!invoke) {
      let initial = ''
      if (workExtensions.length) {
        const location = await systemApi.workDirectory(token).catch(() => null)
        if (location) initial = location.directory.replace(/[\\/]+$/, '') + (location.directory.includes('\\') ? '\\' : '/')
      }
      try { initial ||= localStorage.getItem('geospectrum.last-open-directory') ?? '' } catch { /* optional browser preference */ }
      setPath(value => value || initial)
      setExpanded(true); return
    }
    void open(async () => {
      const directory = workExtensions.length ? await systemApi.workDirectory(token).catch(() => null) : null
      return invoke<string[]>('select_legacy_files', { extensions: options, multiple, workDirectory: directory?.directory })
    })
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
      <div className="legacy-open-heading"><strong>{label}</strong><button type="button" className="icon-button" aria-label="关闭文件打开面板" onClick={() => {setExpanded(false);setError('');if (workExtensions.length) setPath('')}}><X size={14}/></button></div>
    {expanded && <div className="legacy-open-path">
      <label className="field"><span>{onSamples ? '样品文件路径（新版可每行一个）' : multiple ? '文件路径（每行一个）' : '文件路径'} · {options.map(ext => `.${ext}`).join(' / ')}</span>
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
