import { api, type AcquisitionTask } from '../../api'

export const taskPageSize = 50
export type HistoryPage = { offset: number; search: string; more: boolean }

// Retry only the timed-out list GET, never the capture action that led here.
async function readListPart<T>(read: () => Promise<T>, signal?: AbortSignal): Promise<T> {
  try {
    return await read()
  } catch (error) {
    if (!signal || signal.aborted || !(error instanceof DOMException && error.name === 'TimeoutError')) throw error
    return read()
  }
}

export function loadAcquisitionList(token: string, kind: AcquisitionTask['task_kind'],
  offset: number, search: string, signal: AbortSignal) {
  return Promise.all([
    readListPart(() => api.acquisitionOptions(token, signal), signal),
    acquisitionHistory(token, kind, offset, search, { signal })
  ])
}

// Keep the initial list small. A single batch or angle group must never be cut
// at the visible page boundary when the operator opens it for capture.
export async function acquisitionHistory(token: string, kind: AcquisitionTask['task_kind'],
  offset = 0, search = '', { sampleSessionId, signal }: { sampleSessionId?: string; signal?: AbortSignal } = {}) {
  const paged = kind === 'sample' && !sampleSessionId
  const limit = paged ? taskPageSize + 1 : 200
  const tasks: AcquisitionTask[] = []
  for (let start = offset; ; start += limit) {
    const page = await readListPart(() => api.acquisitionTasks(token, kind, false,
      { limit, offset: start, search, sampleSessionId, signal }), signal)
    tasks.push(...page)
    if (paged || page.length < limit) break
  }
  return { tasks: paged ? tasks.slice(0, taskPageSize) : tasks,
    page: { offset, search, more: paged && tasks.length > taskPageSize } }
}
