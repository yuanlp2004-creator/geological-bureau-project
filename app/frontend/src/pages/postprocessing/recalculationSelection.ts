import type { PostProcessingRecalculationOptions } from '../../api/postprocessing'
import type { PostProcessingPageSnapshot } from '../../stores/workbenchStore'

export type RecalculationSelection = {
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
  return options.curve_snapshots.filter(curve => curve.method_version_id === selection.methodVersionId
    && curve.calculation_profile === selection.profile)
}

// "Next line" traverses the list in reverse, retaining the first listed snapshot per line.
export function curvesByLine(curves: Curve[]) {
  return new Map(curves.slice().reverse().map(curve => [curve.line_id, curve]))
}

export function changeSelection(state: RecalculationSelection, change: SelectionChange): RecalculationSelection {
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
      return { ...state, selectedSources: [...ids] }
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
