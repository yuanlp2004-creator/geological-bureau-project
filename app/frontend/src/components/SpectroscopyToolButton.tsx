import type { ButtonHTMLAttributes } from 'react'
import { SpectroscopyIcon, type SpectroscopyIconName } from './SpectroscopyIcon'

export function SpectroscopyToolButton({ icon, label, children, className = '', ...props }:
  Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'title'> & { icon: SpectroscopyIconName; label: string }) {
  return <button type="button" className={`secondary-button inspector-icon-button ${className}`}
    {...props} aria-label={label} title={label}><SpectroscopyIcon name={icon} />{children}</button>
}
