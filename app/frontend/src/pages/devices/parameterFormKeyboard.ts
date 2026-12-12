import type { KeyboardEvent } from 'react'

export function advanceParameterField(event: KeyboardEvent<HTMLFormElement>) {
  const target = event.target
  if (event.key !== 'Enter' || event.nativeEvent.isComposing || !(target instanceof HTMLElement)
    || !target.matches('input, select') || target.matches('[data-numeric-input]:invalid')) return
  const controls = [...event.currentTarget.elements].filter((element): element is HTMLElement =>
    element instanceof HTMLElement && element.tabIndex >= 0 && !element.matches(':disabled') && element.getClientRects().length > 0)
  const index = controls.indexOf(target)
  if (index < 0) return
  event.preventDefault()
  controls[(index + 1) % controls.length].focus()
}
