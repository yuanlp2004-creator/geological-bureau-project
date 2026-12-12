import { useLayoutEffect, useRef, useState } from 'react'
import { saveFile, type SpectrumRecord } from '../../api'
import { useSpectrumRequest } from './useSpectrumRequest'

export function useSpectrumOutput(key: string, isSessionCurrent: () => boolean, onToast: (message: string) => void) {
  const { begin } = useSpectrumRequest(key, isSessionCurrent)
  const pending = useRef<(() => boolean) | null>(null)
  const [busy, setBusy] = useState(false)
  useLayoutEffect(() => { setBusy(false) }, [key])

  const save = async <T extends { blob: Blob; filename: string }>(
    record: SpectrumRecord, format: 'csv' | 'pdf', create: (record: SpectrumRecord) => Promise<T>,
    savedMessage: (path: string, result: T) => string,
  ) => {
    if (pending.current?.()) return
    const isCurrent = begin()
    pending.current = isCurrent
    if (!isCurrent()) return
    setBusy(true)
    try {
      const result = await create(record)
      if (!isCurrent()) return
      const filename = result.filename.match(/filename="?([^";]+)/)?.[1] ?? `spectrum-${record.id.replace(':', '-')}.${format}`
      const path = await saveFile(result.blob, filename)
      if (isCurrent()) onToast(path ? savedMessage(path, result) : '已取消保存')
    } catch (error) {
      if (isCurrent()) onToast(error instanceof Error ? error.message : format === 'csv' ? '导出失败' : '打印准备失败')
    } finally {
      if (isCurrent()) {
        pending.current = null
        setBusy(false)
      }
    }
  }

  return { busy, save }
}
