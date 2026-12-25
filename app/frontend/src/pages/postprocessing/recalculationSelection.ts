import type { PostProcessingRecalculationOptions } from '../../api/postprocessing'
import type { PostProcessingPageSnapshot } from '../../stores/workbenchStore'

export type RecalculationSelection = {
  intensityFile?: PostProcessingPageSnapshot['intensityFile']
  methodVersionId?: number
  profile: PostProcessingPageSnapshot['profile']
  selectedSources: string[]
  selectedCurves: number[]
}

type Curve = PostProcessingRecalculationOptions['curve_snapshots'][number]
export type SelectionChange =
  | { type: 'method'; id?: number }
  | { type: 'profile'; profile: RecalculationSelection['profile'] }
  | { type: 'sources'; ids: string[]; invert: boolean }
  | { type: 'opened'; ids: string[] }
  | { type: 'curve'; curve: Curve; available: Curve[] }
  | { type: 'curves'; available: Curve[]; invert: boolean }
  | { type: 'restore'; selection: RecalculationSelection }

export const initialSelection: RecalculationSelection = {
  profile: 'legacy_2_0_2', selectedSources: [], selectedCurves: []
}

export function availableSnapshots(options: PostProcessingRecalculationOptions, selection: RecalculationSelection) {
  const { pdtOnly, issue } = pdtStatus(options, selection)
  if (issue) return []
  return options.curve_snapshots.filter(curve => curve.method_version_id === selection.methodVersionId
    && (curve.curve_source !== 'method_standards' || pdtOnly)
    && curve.calculation_profile === selection.profile)
}

export function pdtStatus(options: PostProcessingRecalculationOptions, selection: RecalculationSelection) {
  const ids = new Set(selection.selectedSources)
  const selected = (options.sources ?? []).filter(source => ids.has(source.id))
  const pdts = selected.filter(source => source.pdt_versions != null)
  const sampleVersions = new Set(selected.filter(source => source.kind === 'sample').map(source => source.method_version_id))
  const pdtOnly = pdts.length > 0 && pdts.length === ids.size
  const versions = pdts[0]?.pdt_versions?.filter(id => pdts.every(p => p.pdt_versions?.includes(id))) ?? []
  const multipleMethods = new Set((options.methods ?? []).filter(method => versions.includes(method.method_version_id))
    .map(method => method.method_id)).size > 1
  const issue = sampleVersions.size > 1 ? '所选样品来自不同方法版本，请分开重算'
    : sampleVersions.size && !sampleVersions.has(selection.methodVersionId) ? '请选择样品采集时的方法版本'
    : !pdts.length ? '' : pdts.find(p => p.pdt_issue)?.pdt_issue
    || (!versions.length ? '所选 PDT 没有共同匹配的方法版本，请分开重算'
      : selection.profile !== 'legacy_2_0_2' ? 'PDT 只有峰值和背景，请选择旧版兼容'
      : multipleMethods && !selection.methodVersionId ? '多个旧方法与 PDT 布局相同，请核对来源并选择方法版本'
      : !versions.includes(selection.methodVersionId ?? 0) ? '所选方法与 PDT 不匹配，请核对方法版本和曝光区间' : '')
  return { pdtOnly, versions, multipleMethods, issue }
}

// A catalog refresh may return only the newest page. Never submit hidden IDs,
// or silently narrow a batch that still has historical choices.
export function unloadedChoices(options: PostProcessingRecalculationOptions, selection: RecalculationSelection) {
  const sources = new Set(options.sources.map(source => source.id))
  const curves = new Set(options.curve_snapshots.map(curve => curve.id))
  return {
    sources: selection.selectedSources.filter(id => !sources.has(id)),
    curves: selection.selectedCurves.filter(id => !curves.has(id)),
  }
}

// Match against the just-loaded catalog, never the previous file's selection.
export function selectPdt(options: PostProcessingRecalculationOptions, state: RecalculationSelection, auto: boolean) {
  const { pdtOnly, versions, multipleMethods } = pdtStatus(options, state)
  if (!pdtOnly) {
    const available = new Set(availableSnapshots(options, state).map(curve => curve.id))
    return { ...state, selectedCurves: state.selectedCurves.filter(id => available.has(id)) }
  }
  const withCurves = versions.find(id => options.curve_snapshots.some(curve =>
    curve.method_version_id === id && curve.calculation_profile === 'legacy_2_0_2'))
  const next: RecalculationSelection = auto
    ? { ...state, profile: 'legacy_2_0_2', methodVersionId: multipleMethods ? undefined : withCurves ?? versions[0] } : state
  const curves = availableSnapshots(options, next)
  const preferred = new Map<string, number>()
  for (const curve of curves) {
    if (!preferred.has(curve.line_id)) preferred.set(curve.line_id, curve.id)
  }
  return { ...next, selectedCurves: [...preferred.values()] }
}

// "Next line" traverses the list in reverse, retaining the first listed snapshot per line.
export function curvesByLine(curves: Curve[]) {
  return new Map(curves.slice().reverse().map(curve => [curve.line_id, curve]))
}

export function changeSelection(state: RecalculationSelection, change: SelectionChange): RecalculationSelection {
  if (state.intensityFile && (change.type === 'opened'
    || (change.type === 'method' && change.id !== state.methodVersionId)
    || (change.type === 'profile' && change.profile !== state.profile))) {
    state = { ...state, intensityFile: undefined }
  }
  switch (change.type) {
    case 'method':
      return { ...state, methodVersionId: change.id, selectedCurves: [] }
    case 'profile':
      return { ...state, profile: change.profile, selectedCurves: [] }
    case 'opened':
      return { ...state, selectedSources: change.ids, profile: 'legacy_2_0_2',
        selectedCurves: state.profile === 'legacy_2_0_2' ? state.selectedCurves : [] }
    case 'sources': {
      const ids = new Set(state.selectedSources)
      for (const id of change.ids) {
        if (change.invert && ids.has(id)) ids.delete(id)
        else ids.add(id)
      }
      const file = state.intensityFile
      if (file && [...ids].every(id => file.sources.includes(id))) {
        return { ...state, selectedSources: file.sources.filter(id => ids.has(id)) }
      }
      return { ...state, ...(file && { intensityFile: undefined }), selectedSources: [...ids] }
    }
    case 'curve': {
      const { curve, available } = change
      const line = new Set(available.filter(item => item.line_id === curve.line_id).map(item => item.id))
      const otherLines = state.selectedCurves.filter(id => !line.has(id))
      return { ...state, selectedCurves: state.selectedCurves.includes(curve.id) ? otherLines : [...otherLines, curve.id] }
    }
    case 'curves': {
      const selected = new Set(state.selectedCurves)
      const lines = new Set(change.available.filter(curve => selected.has(curve.id)).map(curve => curve.line_id))
      const selectedCurves = [...curvesByLine(change.available).values()]
        .filter(curve => !change.invert || !lines.has(curve.line_id)).map(curve => curve.id)
      return { ...state, selectedCurves }
    }
    case 'restore':
      return change.selection
  }
}
