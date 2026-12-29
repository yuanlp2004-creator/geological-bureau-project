import { TriangleAlert } from 'lucide-react'
import { useState } from 'react'
import type { AnalysisRun } from '../../api'
import { ViewerDialog } from '../spectra/ViewerDialog'

type Messages = AnalysisRun['messages']

export function spectralNotices(messages: Messages) {
  return messages.filter(({ code }) =>
    code === 'analysis.spectral_quality_warning' || code === 'analysis.reference_shift_warning')
    .map(({ message }) => message)
}

export function SpectralNoticeList({ notices }: { notices: string[] }) {
  if (!notices.length) return null
  return <ul className="spectral-notice-list" aria-label="光谱提示明细" tabIndex={0}>
    {notices.map((notice, index) => <li key={index}>{notice}</li>)}
  </ul>
}

export function AnalysisSpectralNotices({ notices, busy }: { notices: string[]; busy: boolean }) {
  const [open, setOpen] = useState(false)
  if (!notices.length) return null
  return <>
    <button type="button" className="secondary-button spectral-notice-button"
      title={notices[notices.length - 1]} aria-haspopup="dialog"
      disabled={busy} onClick={() => setOpen(true)}>
      <TriangleAlert size={15} aria-hidden="true" />
      <span aria-live="polite">光谱提示 {notices.length}</span>
    </button>
    {open && <ViewerDialog title="光谱提示" width={640} onClose={() => setOpen(false)}>
      <SpectralNoticeList notices={notices} />
    </ViewerDialog>}
  </>
}
