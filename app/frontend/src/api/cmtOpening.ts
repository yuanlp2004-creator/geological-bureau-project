export type LegacyOpened = {
  format: string; run_id: string; reused: boolean; source_sha256: string
  method_ids: number[]; record_ids: number[]; task_ids?: number[]
  records?: Array<{id: number; sample_name: string; sample_no: number; layout_json?: string; ignition_json?: string}>
}

export type CmtPreview = {
  source_sha256: string; sample_name: string; band_id: number; ccd_index: number
  exposure: { start: number; end: number }; values: number[]
}

function validPreview(data: CmtPreview) {
  return data && typeof data.source_sha256 === 'string' && typeof data.sample_name === 'string'
    && Number.isInteger(data.ccd_index) && Number.isInteger(data.exposure?.start) && Number.isInteger(data.exposure?.end)
    && Array.isArray(data.values) && data.values.length > 0 && data.values.every(Number.isFinite)
}

// A preview has no record IDs and must never resolve the save operation.
// Older servers still return a single application/json response.
export async function readCmtOpen(response: Response, preview: (data: CmtPreview) => void,
  header?: (name: string, band: number) => void): Promise<LegacyOpened> {
  if (!response.headers.get('Content-Type')?.startsWith('application/x-ndjson')) return response.json()
  const unknown = () => new Error('未能确认文件是否已保存，请刷新核对')
  const reader = response.body?.getReader()
  if (!reader) throw unknown()
  const timeout = setTimeout(() => { void reader.cancel().catch(() => {}) }, 300_000)
  try {
    const decoder = new TextDecoder()
    let prior = ''
    for (;;) {
      const { done, value } = await reader.read().catch(() => { throw unknown() })
      if (done) throw unknown()
      const lines = decoder.decode(value, { stream: true }).split('\n')
      lines[0] = prior + lines[0]
      prior = lines.pop()!
      for (const line of lines) {
        let event
        try { event = JSON.parse(line) } catch { throw unknown() }
        if (event.type === 'error') throw new Error(event.data?.message || '打开谱文件失败')
        if (event.type === 'opened' && event.data?.run_id && event.data.source_sha256
          && Array.isArray(event.data.record_ids)) return event.data
        if (event.type === 'header' && header && typeof event.data?.sample_name === 'string' && Number.isInteger(event.data.band_id)) {
          header(event.data.sample_name, event.data.band_id)
          continue
        }
        if (event.type !== 'preview') throw unknown()
        if (validPreview(event.data)) preview(event.data)
      }
    }
  } finally {
    clearTimeout(timeout)
    reader.releaseLock()
  }
}
