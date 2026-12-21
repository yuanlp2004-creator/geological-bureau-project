import type { ReactNode } from 'react'

/** The illustrative peaks only appear when the plot has no samples to draw. */
export function SpectrumPlaceholder({ heading, children }: { heading: string; children?: ReactNode }) {
  return <div className="spectrum-placeholder">
    <svg aria-hidden="true" viewBox="0 0 80 36" fill="none">
      <path d="M2 30h19c7 0 5-26 11-26s5 26 11 26h3c4 0 4-13 8-13s4 13 9 13h15"
        stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
    </svg>
    <strong>{heading}</strong>
    {children && <span>{children}</span>}
  </div>
}
