import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { api, type CurrentMethodState, type MethodRecord, type MethodOptions } from '../../api'
import { useWorkbenchVisit, type MethodsPageSnapshot, type WorkbenchIdentity } from '../../stores/workbenchStore'
import { methodEditorSection, restoreMethodsSelection } from '../../stores/workbenchRestore'
import type { GuardNavigation } from '../../layout/navigationGuard'
import { appendImportedMethods } from './methodEditorState'

export const viewForSection = (section: MethodsPageSnapshot['editorSection']) => section === 'print' ? 'print-preview' : section

export function useMethodLibrary({
  userId, permissionsKey, methodVersionId, token, initialSection, explicitInitialSection, navigationId,
  onViewChange, onCurrentMethodChange, guardNavigation
}: WorkbenchIdentity & {
  token: string
  initialSection: string | null
  explicitInitialSection: boolean
  navigationId: number
  onViewChange: (view: string) => void
  onCurrentMethodChange: (method: CurrentMethodState) => void
  guardNavigation: GuardNavigation
}) {
  const [methods, setMethods] = useState<MethodRecord[]>([])
  const [options, setOptions] = useState<MethodOptions | null>(null)
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const [editorSection, setEditorSection] = useState<MethodsPageSnapshot['editorSection']>('conditions')
  const [selectedLineId, setSelectedLineId] = useState<string | null>(null)
  const [allowAutoRequests, setAllowAutoRequests] = useState(true)
  const [methodBusy, setBusy] = useState(false)
  const [lineBusy, setLineBusy] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const visit = useWorkbenchVisit('methods', { userId, permissionsKey, methodVersionId }, token)
  const [loadedVisit, setLoadedVisit] = useState<typeof visit | null>(null)
  const loaded = useRef<typeof visit | null>(null)
  const selection = useRef<MethodsPageSnapshot>({ selectedMethodId: null, editorSection: 'conditions', selectedLineId: null })
  const externalSection = useRef<MethodsPageSnapshot['editorSection'] | undefined>(undefined)
  const openedMethodId = useRef<number | null>(null)
  const savedSelection = useRef<MethodsPageSnapshot | null>(null)
  const reportView = useRef(onViewChange)
  useLayoutEffect(() => { reportView.current = onViewChange }, [onViewChange])
  useLayoutEffect(() => {
    selection.current = { selectedMethodId: selectedId, editorSection, selectedLineId }
    if (loadedVisit === visit) visit.save(selection.current)
  }, [visit, loadedVisit, selectedId, editorSection, selectedLineId])
  useLayoutEffect(() => {
    externalSection.current = explicitInitialSection ? methodEditorSection(initialSection) : undefined
    if (loaded.current !== visit || externalSection.current === undefined) return
    setAllowAutoRequests(true)
    setEditorSection(externalSection.current)
  }, [visit, initialSection, explicitInitialSection, navigationId])

  const load = useCallback(async ({ opened, preferredId, request = visit.beginLoad() }: {
    opened?: CurrentMethodState
    preferredId?: number
    request?: ReturnType<typeof visit.beginLoad>
  } = {}) => {
    if (!request.valid()) return null
    try {
      const [nextMethods, nextOptions, nextCurrent] = await Promise.all([
        api.methods(token),
        api.methodOptions(token),
        opened ?? api.currentMethod(token)
      ])
      if (!request.valid()) return null
      if (opened) openedMethodId.current = opened.method_id
      onCurrentMethodChange(nextCurrent)
      if ((nextCurrent.referenced_version?.id ?? null) !== methodVersionId) return true

      const firstLoad = loaded.current !== visit
      const snapshot = request.consume()
      const desiredMethodId = preferredId ?? openedMethodId.current
      const previous = selection.current
      const intent = savedSelection.current ?? (firstLoad ? snapshot : previous)
      const next = restoreMethodsSelection(nextMethods, nextCurrent.method_id,
        desiredMethodId == null ? intent : { ...intent, selectedMethodId: desiredMethodId,
          selectedLineId: intent?.selectedMethodId === desiredMethodId ? intent.selectedLineId : null,
          editorSection: intent?.editorSection ?? 'conditions' },
        firstLoad && !savedSelection.current ? externalSection.current : undefined)
      savedSelection.current = null
      openedMethodId.current = null
      if (firstLoad) setAllowAutoRequests(snapshot === null)
      setMethods(nextMethods.filter(method => method.status !== 'deleted'))
      setOptions(nextOptions)
      setSelectedId(next.selectedMethodId)
      setEditorSection(next.editorSection)
      setSelectedLineId(next.selectedLineId)
      loaded.current = visit
      setLoadedVisit(visit)
      setLoadError(null)
      if (firstLoad && snapshot) reportView.current(viewForSection(next.editorSection))
      return true
    } catch (error) {
      if (!request.valid()) return null
      savedSelection.current = null
      setLoadError(error instanceof Error ? error.message : '无法读取方法数据')
      return false
    }
  }, [methodVersionId, onCurrentMethodChange, token, visit])

  useEffect(() => {
    void load()
  }, [load])
  const selected = methods.find((item) => item.id === selectedId) ?? null
  const selectedVersion = selected?.version ?? null

  const ready = loadedVisit === visit || Boolean(loadError)
  const busy = methodBusy || lineBusy || !ready
  const pending = useRef<ReturnType<typeof visit.beginLoad> | null>(null)
  useLayoutEffect(() => {
    setBusy(false)
    setLoadError(null)
    return () => { pending.current = null }
  }, [visit])

  // One write at a time. A retired visit may finish its HTTP operation, but its
  // receipt must never update another visit or release a newer action's lock.
  async function run<T>(
    request: (scope: ReturnType<typeof visit.beginLoad>) => Promise<T>,
    accept: (result: T) => void | Promise<void>,
    reject: (error: unknown) => void
  ) {
    if (pending.current || busy) return
    const operation = visit.beginLoad()
    if (!operation.valid()) return
    pending.current = operation
    setBusy(true)
    try {
      const value = await request(operation)
      if (operation.valid()) await accept(value)
    } catch (error) {
      if (operation.valid()) reject(error)
    } finally {
      if (pending.current === operation) {
        pending.current = null
        setBusy(false)
      }
    }
  }

  function chooseMethod(id: number) {
    const next = restoreMethodsSelection(methods, id, null)
    openedMethodId.current = null
    savedSelection.current = null
    setAllowAutoRequests(true)
    setSelectedId(next.selectedMethodId)
    setSelectedLineId(next.selectedLineId)
  }

  const chooseSection = (section: MethodsPageSnapshot['editorSection']) => {
    if (section === editorSection) return
    void guardNavigation(() => null, () => {
      setAllowAutoRequests(true)
      setEditorSection(section)
      onViewChange(viewForSection(section))
    })
  }

  function acceptMethod(method: MethodRecord) {
    const lineId = method.changed_line_id ?? selectedLineId
    savedSelection.current = { selectedMethodId: method.id, editorSection, selectedLineId: lineId }
    setSelectedId(method.id)
    setSelectedLineId(lineId)
    // 写入回执已经给出完整方法。后续重读列表失败时也不能再用旧版本提交。
    setMethods(previous => previous.some(item => item.id === method.id)
      ? previous.map(item => item.id === method.id ? method : item)
      : [...previous, method])
  }

  async function acceptOpened(opened: CurrentMethodState) {
    openedMethodId.current = opened.method_id
    onCurrentMethodChange(opened)
    if ((opened.referenced_version?.id ?? null) !== methodVersionId) return true
    return load({ opened })
  }

  async function appendImports() {
    const request = visit.beginLoad()
    if (!request.valid()) return false
    const incoming = await api.methods(token)
    if (!request.valid()) return false
    setMethods(current => appendImportedMethods(current, incoming))
    return true
  }

  return {
    selected, selectedVersion, selectedId, selectedLineId, setSelectedLineId, methods, options, editorSection,
    allowAutoRequests, setAllowAutoRequests, methodBusy, lineBusy, busy, setBusy, setLineBusy, ready, loadError,
    chooseMethod, chooseSection, run, load, acceptMethod, acceptOpened, appendImports
  }
}
