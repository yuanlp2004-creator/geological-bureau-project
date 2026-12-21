import { TriangleAlert } from 'lucide-react'
import type { ReactNode } from 'react'
import './sample-compensation.css'

export function repeatNotices(samples: { repeat_index: number; compensation_notice?: string }[]) {
  return samples.flatMap(item => item.compensation_notice
    ? [`重复 ${item.repeat_index + 1} · ${item.compensation_notice}`] : []).join('。')
}

export function SampleNumber({ notice, children }: { notice?: string; children: ReactNode }) {
  if (!notice) return <>{children}</>
  return <span className="compensated-number">
    <span>{children}</span>
    <span className="compensation-icon" role="img" aria-label={`已补偿，${notice}`} title={notice}>
      <TriangleAlert size={14} strokeWidth={2.5} aria-hidden="true" />
    </span>
  </span>
}

// Only shorten the summary for display. Keep the recorded source frames on hover.
export function briefCompensation(notice: string) {
  return notice.split('。').map(part =>
    part.replace(/短收，已用第 [\d、]+ 帧(?:逐点平均|复制)补偿$/, '缺失，已自动补偿')
  ).join('。')
}

export function CompensationNotice({ notice }: { notice?: string }) {
  return notice ? <p role="status" className="spectral-notice" title={notice}>{briefCompensation(notice)}</p> : null
}
