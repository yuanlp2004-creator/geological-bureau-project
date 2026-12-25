import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { api, type PostProcessingRecalculationOptions, type PostProcessingRun } from '../../api'
import { runPageAction } from '../../layout/runPageAction'
import type { RecalculationPage } from '../../api/postprocessing'
import { restorePostProcessingSelection } from '../../stores/workbenchRestore'
import type { useWorkbenchVisit } from '../../stores/workbenchStore'

type Visit = ReturnType<typeof useWorkbenchVisit<'postprocessing'>>
type Catalog = { options: PostProcessingRecalculationOptions; runs: PostProcessingRun[]; loadedVisit?: Visit }
export type Restored = ReturnType<typeof restorePostProcessingSelection>

type Input = {
  visit: Visit
  token: string
  active: boolean
  onInitialize: (saved: Restored | null, defaultMethod?: number) => void
  onToast: (message: string) => void
}

export function useRecalculationCatalog({ visit, token, active, onInitialize, onToast }: Input) {
  const [catalog, setCatalog] = useState<Catalog>({
    options: { methods: [], sources: [], curve_snapshots: [] }, runs: []
  })
  const initialized = useRef<Visit | null>(null)
  const [loadingPage, setLoadingPage] = useState(false)
  const [curvePages, setCurvePages] = useState<Record<string, number | undefined>>({})
  const generation = useRef(0)
  useLayoutEffect(() => () => { generation.current++ }, [active, visit])

  // History and the source/curve catalog belong to the same refresh. Only the first
  // successful response of a visit can initialize selection or restore the dialog.
  const refresh = useCallback(async (focusResult?: number, historyOnly = false, focusRun?: number) => {
    if (!active) return false
    const request = visit.beginLoad()
    const started = ++generation.current
    setLoadingPage(false)
    const isCurrent = () => request.valid() && started === generation.current
    if (!isCurrent()) return false
    let applied: PostProcessingRecalculationOptions | undefined
    await runPageAction(onToast, '无法加载 S18 数据',
      () => Promise.all([api.postprocessingRecalculations(token),
        historyOnly ? null : api.postprocessingRecalculationOptions(token, { focus_result: focusResult, focus_run: focusRun ?? request.peek()?.intensityFile?.runId })]),
      ([{ runs }, options]) => {
        if (!options) {
          setCatalog(current => ({ ...current, runs }))
          return
        }
        setCurvePages({})
        if (initialized.current !== visit) {
          const saved = request.consume()
          onInitialize(saved && restorePostProcessingSelection(saved, options), options.methods[0]?.method_version_id)
          initialized.current = visit
        }
        setCatalog({ runs, options, loadedVisit: visit })
        applied = options
      }, { isCurrent })
    return isCurrent() && applied
  }, [active, visit, token, onInitialize, onToast])

  useEffect(() => { void refresh() }, [refresh])
  const loadPage = async (page: RecalculationPage) => {
    if (!active || loadingPage || catalog.loadedVisit !== visit) return
    const started = ++generation.current
    await runPageAction(onToast, '无法读取更早记录', () => api.postprocessingRecalculationOptions(token, page), next => {
      setCatalog(current => {
        const options = current.options
        const sources = new Map(options.sources.map(row => [row.id, row]))
        const curves = new Map(options.curve_snapshots.map(row => [row.id, row]))
        for (const row of next.sources) sources.set(row.id, row)
        for (const row of next.curve_snapshots) curves.set(row.id, row)
        // Earlier saved fits precede method-standard fallbacks. Never replace a selected fit.
        const rows = [...curves.values()]
        return { ...current, options: {
          ...options, sources: [...sources.values()],
          curve_snapshots: [...rows.filter(row => row.id > 0), ...rows.filter(row => row.id < 0)],
          ...(page.page === 'results' && { next_result: next.next_result }),
          ...(page.page === 'samples' && { next_sample: next.next_sample }),
        } }
      })
      if (page.page === 'curves') setCurvePages(previous => ({
        ...previous, [`${page.method_version_id}:${page.calculation_profile}`]: next.next_curve
      }))
    }, { isCurrent: () => started === generation.current, setBusy: setLoadingPage })
  }
  return { options: catalog.options, runs: catalog.runs, ready: catalog.loadedVisit === visit, refresh,
    pagination: { loadPage, loadingPage, curvePages } }
}
