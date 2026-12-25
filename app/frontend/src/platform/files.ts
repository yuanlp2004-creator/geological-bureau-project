/** Native file commands and the browser download fallback. */
export async function selectDataDirectory(): Promise<string | null> {
  const invoke = window.__TAURI__?.core?.invoke
  return invoke ? invoke<string | null>('select_data_directory') : null
}

export async function openSampleDirectory(): Promise<void> {
  const invoke = window.__TAURI__?.core?.invoke
  if (!invoke) throw new Error('请在桌面版打开样品文件夹')
  await invoke<void>('open_sample_directory')
}

export async function selectBackupDirectory(current: string): Promise<string | null> {
  const invoke = window.__TAURI__?.core?.invoke
  if (invoke) return invoke<string | null>('select_backup_directory')
  const value = window.prompt('输入备份目录的完整路径', current)
  return value?.trim() || null
}

export async function selectLegacyDirectory(): Promise<string | null> {
  const invoke = window.__TAURI__?.core?.invoke
  if (!invoke) throw new Error('浏览器模式请填写下方文件路径，或在桌面版选择旧版目录。')
  return invoke<string | null>('select_legacy_directory')
}

const exportContentType = (fileName: string): string => {
  const extension = fileName.toLocaleLowerCase().split('.').pop()
  if (extension === 'pdf') return 'application/pdf'
  if (extension === 'csv') return 'text/csv'
  if (extension === 'json' || extension === 'pdt' || extension === 'mtd') return 'application/json'
  if (extension === 'xls') return 'application/vnd.ms-excel'
  if (extension === 'xlsx') return 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
  return 'text/plain'
}

// Business names can contain characters that Windows forbids in a suggested
// filename. Keep the method/sample itself and the document contents intact.
function exportFileName(suggestion: string): string {
  const leaf = suggestion.trim().replace(/[<>:"/\\|?*\x00-\x1f]/g, '_')
  return /^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]) *(?:\.|$)/i.test(leaf) ? '_' + leaf : leaf
}

export async function saveFile(blob: Blob, suggestion: string, isCurrent?: () => boolean): Promise<string | null> {
  const fileName = exportFileName(suggestion)
  if (isCurrent && !isCurrent()) return null
  // 桌面写盘必须经过 Rust 校验边界；只有浏览器开发模式使用对象 URL 下载。
  // 各功能页面不得另行实现第三套保存路径。
  const invoke = window.__TAURI__?.core?.invoke
  if (invoke) {
    const bytes = Array.from(new Uint8Array(await blob.arrayBuffer()))
    if (isCurrent && !isCurrent()) return null
    return invoke<string | null>('save_export_file', { fileName, contentType: exportContentType(fileName), bytes })
  }
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = fileName
  document.body.append(anchor)
  anchor.click()
  anchor.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 0)
  return fileName
}

export const savePdfFile = saveFile
