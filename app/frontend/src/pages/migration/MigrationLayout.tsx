import { useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { ChevronRight } from 'lucide-react'

type Props = {
  sourceTitle: string
  source: ReactNode
  history: ReactNode
  reportId?: string
  sourceName?: string
  report?: ReactNode
  keepSourceOpen?: boolean
}

export function MigrationLayout({ sourceTitle, source, history, reportId, sourceName, report, keepSourceOpen = false }: Props) {
  const sourceId = useId()
  const toggleRef = useRef<HTMLButtonElement>(null)
  const [sourceOverride, setSourceOverride] = useState<{ reportId: string; expanded: boolean } | null>(null)
  const expanded = !reportId || (sourceOverride?.reportId === reportId ? sourceOverride.expanded : keepSourceOpen)

  useLayoutEffect(() => {
    const toggle = toggleRef.current
    if (keepSourceOpen || !toggle?.getClientRects().length) return

    const viewport = toggle.closest('.page-scroll-region')
    if (viewport) viewport.scrollTop = 0
    if (toggle.closest('.migration-layout')?.contains(document.activeElement)) toggle.focus({ preventScroll: true })
  }, [reportId, keepSourceOpen])

  return <div className="migration-layout-container">
    <div className="migration-layout" data-has-report={Boolean(reportId)}>
      <div className="migration-layout-source">
        {reportId && <button ref={toggleRef} type="button" className="migration-source-toggle"
          aria-controls={sourceId} aria-expanded={expanded}
          onClick={() => setSourceOverride({ reportId, expanded: !expanded })}>
          <ChevronRight size={16} aria-hidden="true" />
          <strong>{sourceTitle}</strong>
          <span title={sourceName}>{sourceName || '未记录源文件名'}</span>
        </button>}
        <div id={sourceId} className="migration-source-content" data-collapsed={!expanded}>{source}</div>
      </div>
      {reportId && <div className="migration-layout-report">{report}</div>}
      <div className="migration-layout-history">{history}</div>
    </div>
  </div>
}
