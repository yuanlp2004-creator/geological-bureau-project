import { useCallback, useLayoutEffect, useRef, useState } from 'react'
import type { SpectrumRecordSummary } from '../../api'
import { workbenchStore, type SpectrumViewerSnapshot } from '../../stores/workbenchStore'

type RestoreIntent =
  | { phase: 'list'; snapshot: SpectrumViewerSnapshot }
  | { phase: 'viewport'; snapshot: SpectrumViewerSnapshot; recordId: string }

export function useSpectrumRestoration(
  scopeKey: string | null, userId: number | undefined, hasExplicitTarget: boolean,
  applyFilters: (snapshot: SpectrumViewerSnapshot) => void,
) {
  const intent = useRef<RestoreIntent | null>(null)
  const revision = useRef<number | null>(null)
  const [queryReady, setQueryReady] = useState(!scopeKey || hasExplicitTarget)
  const [restoreApplied, setRestoreApplied] = useState(false)
  const isSessionCurrent = useCallback(() => userId === undefined || revision.current === workbenchStore.getSessionRevision(userId), [userId])

  useLayoutEffect(() => {
    if (!scopeKey || userId === undefined) return
    revision.current = workbenchStore.getSessionRevision(userId)
    if (hasExplicitTarget) return
    const snapshot = workbenchStore.consumeSpectrumSnapshot(scopeKey)
    if (snapshot) {
      intent.current = { phase: 'list', snapshot }
      applyFilters(snapshot)
    }
    setQueryReady(true)
    return () => {
      const pending = intent.current
      intent.current = null
      if (pending && isSessionCurrent() && !workbenchStore.peekSpectrumSnapshot(scopeKey)) {
        workbenchStore.saveSpectrumSnapshot(scopeKey, pending.snapshot)
      }
    }
  }, [scopeKey, userId, hasExplicitTarget, applyFilters, isSessionCurrent])

  const cancelRestore = () => { intent.current = null }
  const matchList = useCallback((records: SpectrumRecordSummary[], first: SpectrumRecordSummary | undefined) => {
    const pending = intent.current
    if (!pending) return null
    const { snapshot } = pending
    const restored = records.find(item => item.id === snapshot.selectedId)
    const record = restored ?? first
    intent.current = record ? { phase: 'viewport', snapshot, recordId: record.id } : null
    return { snapshot, record, restored, missing: pending.phase === 'list' && Boolean(snapshot.selectedId) && !restored }
  }, [])
  const hasPendingViewport = (recordId: string | null) => intent.current?.phase === 'viewport' && intent.current.recordId === recordId
  const takeViewport = (recordId: string) => {
    const pending = intent.current
    if (pending?.phase !== 'viewport' || pending.recordId !== recordId) return null
    intent.current = null
    // Persist the restored view even when its values match every default.
    setRestoreApplied(true)
    return pending.snapshot
  }
  const persist = (snapshot: SpectrumViewerSnapshot) => {
    if (scopeKey && isSessionCurrent() && !intent.current) workbenchStore.saveSpectrumSnapshot(scopeKey, snapshot)
  }
  return { queryReady, restoreApplied, isSessionCurrent, cancelRestore, matchList, hasPendingViewport, takeViewport, persist }
}
