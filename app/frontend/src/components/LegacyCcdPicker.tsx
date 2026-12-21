import type { SelectHTMLAttributes } from 'react'
import { SpectroscopyIcon } from './SpectroscopyIcon'

/** FmView.TbSelCcd: the CCD grid icon and its adjacent dropdown arrow. */
export function LegacyCcdPicker({ children, 'aria-label': title, ...props }:
  Omit<SelectHTMLAttributes<HTMLSelectElement>, 'title'> & { 'aria-label': string }) {
  return <label className="legacy-ccd-picker" data-disabled={props.disabled || undefined} title={title}>
    <SpectroscopyIcon name="select-ccd" /><span className="legacy-ccd-arrow" aria-hidden="true" />
    <select {...props} aria-label={title} title={title}>{children}</select>
  </label>
}
