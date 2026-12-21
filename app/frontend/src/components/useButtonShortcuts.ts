import { useEffect, type RefObject } from 'react'

export function useButtonShortcuts(root: RefObject<HTMLElement | null>, active = true,
  lineSelector?: RefObject<HTMLSelectElement | null>) {
  useEffect(() => {
    if (!active) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (!root.current || event.defaultPrevented || event.isComposing || event.getModifierState('AltGraph')) return
      const target = event.target instanceof Element ? event.target : null
      const key = event.key === ' ' ? 'Space' : event.key
      const chord = `${event.ctrlKey ? 'Control+' : ''}${event.altKey ? 'Alt+' : ''}${event.shiftKey ? 'Shift+' : ''}${event.metaKey ? 'Meta+' : ''}${key}`.toLowerCase()
      const button = [...root.current.querySelectorAll<HTMLButtonElement>('button[aria-keyshortcuts]')]
        .find(button => button.getAttribute('aria-keyshortcuts')?.toLowerCase().split(' ').includes(chord))
      if (!button) return
      const lineCalibration = target !== null && target === lineSelector?.current && (chord === 'f5' || chord === 'f6')
      if ((!lineCalibration && target?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="textbox"], [role="menu"]'))
        || document.querySelector('dialog[open], [aria-modal="true"]')) {
        if (/^F\d+$/.test(key)) event.preventDefault()
        return
      }
      if (event.key === ' ' && target?.closest('button, a[href], [role="button"]')) return
      if (event.ctrlKey && event.key.toLowerCase() === 'c'
        && (target?.closest('[data-sample-cell], .sample-number-scroll') || window.getSelection()?.isCollapsed === false)) return
      event.preventDefault()
      if (!event.repeat && !button.matches(':disabled')) button.click()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [root, active, lineSelector])
}
