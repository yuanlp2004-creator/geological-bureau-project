import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { api, type PostProcessingRecalculationOptions, type PostProcessingRun } from '../../api'
import { runPageAction } from '../../layout/runPageAction'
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
  const generation = useRef(0)
  useLayoutEffect(() => () => { generation.current++ }, [active, visit])

  // History and the source/curve catalog belong to the same refresh. Only the first
  // successful response of a visit can initialize selection or restore the dialog.
  const refresh = useCallback(async () => {
    if (!active) return false
    const request = visit.beginLoad()
    const started = generation.current
    const isCurrent = () => request.valid() && started === generation.current
    if (!isCurrent()) return false
    let applied = false
    await runPageAction(onToast, '无法加载 S18 数据',
      () => Promise.all([api.postprocessingRecalculations(token), api.postprocessingRecalculationOptions(token)]),
      ([{ runs }, options]) => {
        if (initialized.current !== visit) {
          const saved = request.consume()
          onInitialize(saved && restorePostProcessingSelection(saved, options), options.methods[0]?.method_version_id)
          initialized.current = visit
        }
        setCatalog({ runs, options, loadedVisit: visit })
        applied = true
      }, { isCurrent })
    return applied && isCurrent()
  }, [active, visit, token, onInitialize, onToast])

  useEffect(() => { void refresh() }, [refresh])
  return { options: catalog.options, runs: catalog.runs, ready: catalog.loadedVisit === visit, refresh }
}
