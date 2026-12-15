import { type ReactNode } from 'react'
import './advanced-settings.css'

export function AdvancedSettings({ title, children, className = '' }: {
  title: string
  children: ReactNode
  className?: string
}) {
  return (
    <section className={`advanced-settings ${className}`}>
      <h3>{title}</h3>
      <div className="advanced-settings-body">{children}</div>
    </section>
  )
}
