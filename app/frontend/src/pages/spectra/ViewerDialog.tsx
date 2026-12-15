import { useEffect, useRef, type FormEventHandler, type ReactNode } from 'react'

/** Only the operation opened from the current viewer is mounted. */
export function ViewerDialog({ title, onClose, children, onChangeCapture, closeDisabled = false, width }: {
  title: string; onClose: () => void; children: ReactNode; closeDisabled?: boolean
  width?: number
  onChangeCapture?: FormEventHandler<HTMLDialogElement>
}) {
  const root=useRef<HTMLDialogElement>(null)
  useEffect(()=>{if(root.current&&!root.current.open)root.current.showModal()},[])
  return <dialog ref={root} className="viewer-operation-dialog" aria-label={title} style={width ? { width } : undefined}
    onChangeCapture={onChangeCapture}
    onCancel={event => { if (closeDisabled) event.preventDefault(); else onClose() }} onClose={onClose}>
    <header><h2>{title}</h2><button type="button" aria-label={`关闭${title}`} disabled={closeDisabled} onClick={onClose}>×</button></header>
    {children}
  </dialog>
}
