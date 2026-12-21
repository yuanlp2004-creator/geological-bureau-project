import { useLayoutEffect, useRef, useState } from 'react'
import { api, type AnalysisCurveSnapshot } from '../../api'
import type { RecalculationCurveDetail, RecalculationCurveDraft } from '../../api/postprocessing'
import type { StandardCurveAdjustment } from '../analysis/StandardCurveWorkspace'
import { runPageAction } from '../../layout/runPageAction'
import type { RecalculationSelection } from './recalculationSelection'

type CurveWorkspace = Pick<AnalysisCurveSnapshot, 'points' | 'fit_mode' | 'coordinate_type'>
type WorkingCurve = {
  workspace: CurveWorkspace
  snapshot?: AnalysisCurveSnapshot
  previousSnapshot?: AnalysisCurveSnapshot
  fittedRequest?: RecalculationCurveDraft
}

type Input = {
  token: string
  active: boolean
  editable: boolean
  curveId?: number
  selection: RecalculationSelection
  onToast: (message: string) => void
}

export function useRecalculationCurves({ token, active, editable, curveId, selection, onToast }: Input) {
  const [curveDetails, setCurveDetails] = useState<RecalculationCurveDetail>()
  const [curveError, setCurveError] = useState('')
  const [drafts, setDrafts] = useState<Record<number, WorkingCurve>>({})
  const [fitting, setFitting] = useState(false)
  const fittingRequest = useRef<symbol | null>(null)
  const details = curveDetails?.snapshot.id === curveId ? curveDetails : undefined
  const draft = curveId == null ? undefined : drafts[curveId]
  const workspace = draft?.workspace ?? details?.snapshot
  const draftPending = selection.selectedCurves.some(id => drafts[id] && !drafts[id].fittedRequest)

  useLayoutEffect(() => {
    setCurveError('')
    setCurveDetails(undefined)
    if (!active || curveId == null) return
    let cancelled = false
    void api.postprocessingRecalculationCurve(token, curveId).then((next) => {
      if (!cancelled) setCurveDetails(next)
    }).catch((error) => {
      if (!cancelled) setCurveError(error instanceof Error ? error.message : '无法读取曲线快照')
    })
    return () => { cancelled = true }
  }, [active, curveId, token])

  // Switching away and back must not make an old fit valid again.
  useLayoutEffect(() => {
    setFitting(false)
    return () => { fittingRequest.current = null }
  }, [active, curveId, selection, token])

  const fitDraft = async (id: number, value: CurveWorkspace) => {
    if (!editable || fitting) return
    const ticket = Symbol()
    fittingRequest.current = ticket
    const request: RecalculationCurveDraft = {
      fit_mode: value.fit_mode, coordinate_type: value.coordinate_type,
      points: value.points.map(({ point_index, active, adjusted_intensity }) => ({ point_index, active, adjusted_intensity })),
    }
    return runPageAction(onToast, '拟合失败', () => api.fitPostprocessingRecalculationCurve(token, id, request), ({ snapshot }) => {
      setDrafts((current) => ({
        ...current,
        [id]: { workspace: snapshot, snapshot, previousSnapshot: current[id]?.snapshot ?? details?.snapshot, fittedRequest: request },
      }))
      onToast('重算草稿已拟合')
    }, { setBusy: setFitting, isCurrent: () => fittingRequest.current === ticket })
  }

  const adjustDraft = (action: StandardCurveAdjustment, _message: string, refit?: boolean) => {
    if (curveId == null || !workspace || !editable || fitting) return
    let value = { ...workspace }
    if (action.action === 'set_fit') value.fit_mode = action.fit_mode
    else {
      value = { ...value, points: workspace.points.map((point) => {
        if (action.action === 'restore_all') return { ...point, adjusted_intensity: point.original_intensity }
        if (point.point_index !== action.point_index) return point
        if (action.action === 'set_active') return { ...point, active: action.active }
        return { ...point, adjusted_intensity: action.action === 'restore' ? point.original_intensity : action.adjusted_intensity }
      }) }
    }
    setDrafts((current) => ({
      ...current,
      [curveId]: { ...current[curveId], workspace: value, fittedRequest: undefined },
    }))
    if (selection.profile === 'legacy_2_0_2' && refit) void fitDraft(curveId, value)
  }

  const restoreDraft = () => {
    if (curveId == null) return
    setDrafts(current => {
      const next = { ...current }
      delete next[curveId]
      return next
    })
  }
  return { details, draft, drafts, draftPending, workspace, curveError, fitting, fitDraft, adjustDraft, restoreDraft,
    clearDrafts: () => setDrafts({}) }
}
