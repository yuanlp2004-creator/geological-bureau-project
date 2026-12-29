import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { api, type AcquisitionOptions, type AcquisitionTask } from '../../api'
import { hardwareLockStore } from '../../stores/hardwareLockStore'
import type { PreliminaryConditions } from '../../api/system'
import { activeCaptureTask, captureActivity } from './captureConnection'
import { updateCaptureTask } from './CaptureTurnPages'
import { acquisitionHistory, loadAcquisitionList, type HistoryPage, type QueueScope } from './acquisitionHistory'
import { sampleSessionId } from './captureRecords'

export function useAcquisitionHistory(token: string, taskKind: AcquisitionTask['task_kind'], active: boolean,
  screen: 'tasks' | 'capture', initialize: (saved?: PreliminaryConditions) => void, onToast: (message: string) => void) {
  const isSample = taskKind === 'sample'
  const owner = isSample ? 'sample-acquisition' as const : 'evaporation-acquisition' as const
  const recovery = useMemo(() => ({ owner, read: async () =>
    captureActivity(activeCaptureTask(await api.acquisitionTasks(token, taskKind, false))) }), [owner, token, taskKind])
  const title = isSample ? '样品摄谱' : '蒸发摄谱'
  const [options, setOptions] = useState<AcquisitionOptions | null>(null)

  const [tasks, setTasks] = useState<AcquisitionTask[]>([])
  const [historyPage, setHistoryPage] = useState<HistoryPage>({ offset: 0, search: '', more: false })
  const [selected, setSelected] = useState<AcquisitionTask | null>(null)
  const [loading, setLoading] = useState(true)
  const [listError, setListError] = useState<string | null>(null)
  const selectionGeneration = useRef(0)
  // An immediate return from the list to the very same checked draft must not trigger another exposure.
  const checkedDraft = useRef<{ id: number; profile: number; at: number } | null>(null)
  const rememberDraftCheck = (task: AcquisitionTask) => {
    checkedDraft.current = task.status === 'draft' && task.profile.transport === 'serial' && !task.position_controlled
      ? { id: task.id, profile: task.device_profile_id, at: Date.now() } : null
  }
  useEffect(() => { checkedDraft.current = null }, [active, token, taskKind])
  const listRequest = useRef<AbortController | null>(null)
  useEffect(() => () => listRequest.current?.abort(), [token, taskKind])
  const load = useCallback(async (offset = 0, search = '', queue?: QueueScope) => {
    checkedDraft.current = null
    listRequest.current?.abort()
    const controller = new AbortController()
    listRequest.current = controller
    const { signal } = controller
    const observation = hardwareLockStore.observation(token)
    setLoading(true)
    try {
      const [nextOptions, history] = await loadAcquisitionList(token, taskKind, offset, search, signal, queue)

      if (signal.aborted) return
      if (!isSample) initialize(nextOptions.preliminary_defaults?.evaporation)
      const matchingTasks = history.tasks.filter((item) => item.task_kind === taskKind)
      const held = hardwareLockStore.getSnapshot()
      if (held.activeOwner === owner && held.activeTaskId != null && !matchingTasks.some(item => item.id === held.activeTaskId)) {
        const task = await api.acquisitionTask(token, held.activeTaskId)
        if (signal.aborted) return
        if (task.task_kind === taskKind) matchingTasks.unshift(task)
      }
      hardwareLockStore.observeCapture(observation, owner, captureActivity(activeCaptureTask(matchingTasks)))
      setOptions(nextOptions)
      setListError(null)
      setHistoryPage(history.page)
      setTasks(matchingTasks)
      setSelected((current) =>
        matchingTasks.find((item) => item.id === current?.id) ?? matchingTasks[0] ?? null
      )
    } catch (error) {
      if (!signal.aborted) {
        const message = error instanceof Error ? error.message : `无法读取${title}配置`
        if (isSample) {
          setHistoryPage({ offset, search, queue, more: false })
          setListError(message)
        } else onToast(message)
      }
    } finally {
      if (!signal.aborted) setLoading(false)
      controller.abort()
      if (listRequest.current === controller) listRequest.current = null
    }
  }, [isSample, onToast, owner, taskKind, title, token, initialize])

  useEffect(() => {
    void load()
  }, [load])
  // A capture may append tasks or restore older members of the same batch.
  // Re-read the list when leaving it, keeping the user's search and page.
  const lastScreen = useRef(screen)
  useEffect(() => {
    if (lastScreen.current === 'capture' && screen === 'tasks' && isSample)
      void load(historyPage.offset, historyPage.search, historyPage.queue)
    lastScreen.current = screen
  }, [screen, isSample, historyPage, load])
  const selectedNeedsPoints = selected?.last_event?.ccds.some((item) => !Array.isArray(item.points)) ?? false

  useEffect(() => {
    if (screen !== 'capture' || !selected || !selectedNeedsPoints) return
    let cancelled = false

    const taskId = selected.id

    const generation = selectionGeneration.current
    const observation = hardwareLockStore.observation(token)
    void api
      .acquisitionTask(token, taskId, true)
      .then((next) => {
        if (cancelled || generation !== selectionGeneration.current) return
        hardwareLockStore.observeCapture(observation, owner, captureActivity(next), taskId)
        setSelected((current) => (current?.id === taskId ? next : current))
        setTasks(current => updateCaptureTask(current, next))
      })
      .catch((error) => {
        if (!cancelled && generation === selectionGeneration.current)
          onToast(error instanceof Error ? error.message : '无法读取采集曲线')
      })
    return () => {
      cancelled = true
    }
  }, [onToast, owner, screen, selected, selectedNeedsPoints, token])

  const knownTasks = useRef(tasks)
  useLayoutEffect(() => { knownTasks.current = tasks }, [tasks])
  const reloadAfterFailure = useCallback(async (id: number, generation: number, preheat = false) => {
    checkedDraft.current = null
    try {
      const fresh = await api.acquisitionTasks(token, taskKind, false)
      const running = activeCaptureTask(fresh)
      const next = running ?? (preheat ? fresh.find(item => item.sample_kind === 'preheat'
        && item.excitation_condition.preheat_source_task_id === id && !knownTasks.current.some(known => known.id === item.id)) : undefined)
        ?? fresh.find(item => item.id === id) ?? await api.acquisitionTask(token, id, true)
      if (generation !== selectionGeneration.current) return
      setTasks(current => updateCaptureTask([...fresh, ...current.filter(t => !fresh.some(item => item.id === t.id))], next))

      setSelected(next)
      return next
    } catch (failure) {
      if (generation === selectionGeneration.current)
        onToast(failure instanceof Error ? failure.message : '无法重新读取摄谱状态，请刷新后再试')
    }
  }, [token, taskKind, onToast])

  async function sessionMembers(task: AcquisitionTask) {
    const sessionId = sampleSessionId(task)
    // A queue row can represent many tasks even on a single, unfiltered page.
    if (!isSample || !sessionId || !(task.queue_id != null || historyPage.more || historyPage.offset || historyPage.search)) return []
    return (await acquisitionHistory(token, 'sample', 0, '', { sampleSessionId: sessionId })).tasks
  }

  function needsConnection(task: AcquisitionTask) {
    const checked = checkedDraft.current
    const recent = checked?.id === task.id && checked.profile === task.device_profile_id
      && task.status === 'draft' && Date.now() - checked.at < 60_000
    if (!recent) checkedDraft.current = null
    return !recent && ['draft', 'between_repeats'].includes(task.status)
  }

  return {
    owner, recovery, title, loading, load, options, setOptions, tasks, setTasks, selected, setSelected,
    historyPage, setHistoryPage, listError, selectionGeneration, sessionMembers, reloadAfterFailure, checkedDraft,
    rememberDraftCheck, needsConnection
  }
}
