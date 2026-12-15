import { useLayoutEffect, useRef, type ComponentPropsWithoutRef } from 'react'
import selectionStyles from '../styles/text-selection.css?inline'

type Props = ComponentPropsWithoutRef<'iframe'> & {
  srcDoc: string
  fit?: 'curve' | 'report' | 'intensity'
}

export function PreviewFrame({ srcDoc, fit, ...props }: Props) {
  const ref = useRef<HTMLIFrameElement>(null)
  useLayoutEffect(() => {
    const frame = ref.current
    if (!frame || !fit) return // 方法打印沿用纸张尺寸及独立沙箱。
    let observer: ResizeObserver | undefined
    const measureDocument = () => {
      observer?.disconnect()
      const body = frame.contentDocument?.body
      if (!body?.firstElementChild) return
      let columns = 1
      for (const table of body.querySelectorAll('table')) {
        const count = table.rows[0]?.cells.length ?? 0
        columns = Math.max(columns, count)
        if (fit === 'report') table.style.setProperty('--table-min', `${count * 94}px`)
      }
      let width = Math.max(650, 60 + columns * 165)
      if (fit === 'intensity') width = Math.max(600, 80 + columns * 155)
      if (fit === 'curve') width = body.querySelector('svg') ? 880 : 780
      frame.style.setProperty('--document-width', `${Math.min(width, 1440)}px`)
      // 正文高度不含视窗留白，也不受滚动位置影响。放大、缩小和换行时都重新计算。
      const resize = () => {
        const style = getComputedStyle(body)
        const margins = parseFloat(style.marginTop) + parseFloat(style.marginBottom)
        const border = frame.offsetHeight - frame.clientHeight
        const height = Math.ceil(body.getBoundingClientRect().height + margins + border)
        frame.style.height = `${height}px`
      }
      resize()
      observer = new ResizeObserver(resize)
      observer.observe(body)
    }
    frame.addEventListener('load', measureDocument)
    return () => {
      frame.removeEventListener('load', measureDocument)
      observer?.disconnect()
    }
  }, [fit, srcDoc])
  const screen = fit ? `@media screen {
    body { display: flow-root; overflow-wrap: anywhere; }
    table { min-width: var(--table-min, 0); }
    thead { position: sticky; top: 0; background: white; }
    ${fit === 'report' ? 'body { margin: 16px } h1 { margin-top: 0 } body > :last-child { margin-bottom: 0 }' : ''}
  }` : ''
  const styles = `<style>${selectionStyles}${screen}</style>`
  const previewHtml = srcDoc.replace('</head>', () => styles + '</head>')
  return <iframe ref={ref} data-fit={fit} {...props} srcDoc={previewHtml} />
}
