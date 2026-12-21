import { useEffect, useState } from 'react'
import { api } from '../api'
import type { AnalysisSampleNumber } from '../api/analysis'
import type { SpectrumSampleNumbers } from '../api/spectrumViewer'
import { AnalysisSampleNamesDialog } from '../pages/analysis/AnalysisSampleNamesDialog'
import { ViewerDialog } from '../pages/spectra/ViewerDialog'

const standardNames = new Set<string>()

function currentEntries(records: SpectrumSampleNumbers['records']): AnalysisSampleNumber[] {
  const entries: AnalysisSampleNumber[] = []
  let previousNumber = 0
  let previousGroup: string | null | undefined
  for (const { sample_name: name, sample_no: number, number_group: group } of records) {
    const previous = entries[entries.length - 1]
    if (name && previous?.name === name && group === previousGroup && number === previousNumber && previous.repeats < 10) {
      previous.repeats++
    } else {
      entries.push({ name: name ?? '', repeats: name ? 1 : 0 })
    }
    previousNumber = number
    previousGroup = group
  }
  while (entries.length && !entries[entries.length - 1].name) entries.pop()
  return entries
}

export function SpectrumSampleNumbersDialog({ token, group, mode = 'edit', canUseFiles = false, initialSnapshot, onSaved, onClose }: {
  token: string
  group: string
  initialSnapshot?: SpectrumSampleNumbers
  canUseFiles?: boolean
  mode?: 'edit' | 'clear'
  onSaved: (snapshot: SpectrumSampleNumbers) => void
  onClose: () => void
}) {
  const [snapshot, setSnapshot] = useState<SpectrumSampleNumbers | null>(initialSnapshot ?? null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (initialSnapshot) { setSnapshot(initialSnapshot); return }
    const controller = new AbortController()
    setSnapshot(null)
    setError('')
    void api.spectrumSampleNumbers(token, group, controller.signal).then(setSnapshot).catch(failure => {
      if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : '无法读取样号')
    })
    return () => controller.abort()
  }, [token, group, initialSnapshot])

  const save = async (entries: AnalysisSampleNumber[], importedFile = false) => {
    if (!snapshot || busy) return false
    setBusy(true)
    try {
      onSaved(await api.saveSpectrumSampleNumbers(token, group, snapshot.revision, entries, mode === 'edit' && importedFile))
      return true
    } finally {
      setBusy(false)
    }
  }

  if (mode === 'edit' && snapshot) return <AnalysisSampleNamesDialog token={token}
    initialEntries={currentEntries(snapshot.records)} capacity={snapshot.records.length}
    methodStandardNames={standardNames} bandEvidence={[]} allowEmpty enableFiles={canUseFiles}
    busy={busy} onSave={save} onClose={onClose}/>

  const title = mode === 'clear' ? '清除样品编号' : '输入样号'
  return <ViewerDialog width={400} title={title} onClose={onClose} closeDisabled={busy}>
    {error ? <p role="alert">{error}</p> : !snapshot ? <p>正在读取样号…</p> : <>
      <p>清除当前 {snapshot.records.length} 条谱图记录中的样品编号？</p>
      <div className="viewer-dialog-actions">
        <button type="button" className="primary-button" disabled={busy} onClick={() => void save([]).then(saved => {
          if (saved) onClose()
        }).catch(failure => setError(failure instanceof Error ? failure.message : '清除样号失败，请重试。'))}>清除样号</button>
        <button type="button" className="secondary-button" disabled={busy} onClick={onClose}>取消</button>
      </div>
    </>}
  </ViewerDialog>
}
