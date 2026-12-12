import type { ButtonHTMLAttributes } from 'react'
import { SpectroscopyToolButton } from '../../components/SpectroscopyToolButton'

export function SampleInputToolButton({ icon, label, ...props }:
  Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'title'> & { icon: 'input-samples' | 'insert-sample' | 'clear-samples'; label: string }) {
  return <SpectroscopyToolButton icon={icon} label={label} {...props} />
}
