import { useEffect, useRef, useState } from 'react'
import { api } from '../../api'
import { SpectrumSampleNumbersDialog } from '../../components/SpectrumSampleNumbersDialog'
import { SpectroscopyToolButton } from '../../components/SpectroscopyToolButton'

type Snapshot = Awaited<ReturnType<typeof api.spectrumSampleNumbers>>

export function useCaptureRecordNumbers(token: string, group: string | null, recordIds: string,
  canRead: boolean, canWrite: boolean, busy: boolean, onToast: (message: string) => void) {
  const key = canRead && group && recordIds ? JSON.stringify([token, group, recordIds]) : ''
  const [loaded, setLoaded] = useState<{ key: string; value: Snapshot } | null>(null)
  const [dialog, setDialog] = useState<'edit' | 'clear' | null>(null)
  const [locked, setLocked] = useState('')
  const generation = useRef(0)
  useEffect(() => {
    const ticket = ++generation.current
    setLoaded(null)
    setDialog(null)
    setLocked('')
    if (key && group) {
      void api.spectrumSampleNumbers(token, group).then(value => {
        if (generation.current === ticket) setLoaded({ key, value })
      }).catch(error => {
        if (generation.current === ticket) onToast(error instanceof Error ? error.message : '读取已摄样品编号失败')
      })
    }
    return () => { generation.current++ }
  }, [key, group, token, onToast])

  const snapshot = loaded?.key === key ? loaded.value : undefined
  const names = new Map(snapshot?.records.map(record => [record.record_id, record]))
  const hasNames = snapshot?.records.some(record => record.sample_name || record.sample_no > 0)
  const canEdit = Boolean(key && canWrite && !busy)
  const recordLocked = Boolean(key && locked === key)
  const edit = () => setDialog('edit')
  const ticket = generation.current
  return { names, recordLocked,
    actions: <>
      <SpectroscopyToolButton icon="sample-list-input" label="录入列表样品编号" disabled={!canEdit} onClick={edit} />
      <SpectroscopyToolButton icon="sample-list-clear" label="清除已摄样品编号" disabled={!canEdit || !hasNames} onClick={() => setDialog('clear')} />
      <SpectroscopyToolButton icon={recordLocked ? 'record-unlock' : 'record-lock'} label={recordLocked ? '解锁谱带记录' : '锁定谱带记录'}
        aria-pressed={recordLocked} disabled={busy || !hasNames} onClick={() => setLocked(recordLocked ? '' : key)} />
    </>,
    dialog: canEdit && dialog && group && <SpectrumSampleNumbersDialog token={token} group={group} mode={dialog}
      onClose={() => setDialog(null)} onSaved={value => {
        if (ticket === generation.current) { setLoaded({ key, value }); setLocked(''); setDialog(null) }
      }} />
  }
}
