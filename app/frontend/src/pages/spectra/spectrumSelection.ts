import type { SpectrumRecordSummary } from '../../api'
import type { SpectrumViewerSnapshot } from '../../stores/workbenchStore'

type Selection = Pick<SpectrumViewerSnapshot, 'selectedId' | 'priorityId' | 'multiMode' | 'showRecords'
  | 'recordLocked' | 'ccd' | 'line' | 'mode' | 'exposureStart' | 'exposureEnd'> & {
  overlayIds: string[]
  rangeSelection: string[]
}

export const initialSelection: Selection = {
  selectedId: null, priorityId: null, overlayIds: [], rangeSelection: [], multiMode: 'auto',
  showRecords: true, recordLocked: false, ccd: 0, line: 0, mode: 'mean', exposureStart: 1, exposureEnd: 1,
}

const defaultMode = (record: SpectrumRecordSummary): Selection['mode'] =>
  record.kind !== 'result' ? 'mean' : record.matrix_kind === 'peak_back' ? 'peak' : 'value'

const matchingBand = (record: SpectrumRecordSummary, angle: number) =>
  Math.max(0, record.turn_bands?.findIndex(band => Math.abs(band.angle_deg - angle) <= 1e-6) ?? -1)

type Action =
  | { type: 'open' }
  | { type: 'catalog'; records: SpectrumRecordSummary[]; requestedId?: string; angle?: number; restore?: SpectrumViewerSnapshot }
  | { type: 'select'; record: SpectrumRecordSummary; preserveBand: boolean; angle: number }
  | { type: 'overlay'; id: string }
  | { type: 'range'; ids: string[] }
  | { type: 'loadMulti' }
  | { type: 'view'; multi: boolean }
  | { type: 'priority'; id: string }
  | { type: 'band'; ccd: number }
  | { type: 'line'; line: number }
  | { type: 'mode'; mode: Selection['mode'] }
  | { type: 'exposure'; start: number; end: number }
  | { type: 'lock'; locked: boolean }
  | { type: 'list'; visible: boolean }

function select(state: Selection, record: SpectrumRecordSummary, ccd: number): Selection {
  const sameRecord = state.selectedId === record.id
  return {
    ...state, selectedId: record.id, priorityId: record.id, overlayIds: [], rangeSelection: [],
    ccd, line: 0, mode: defaultMode(record),
    exposureStart: sameRecord ? state.exposureStart : 1,
    exposureEnd: sameRecord ? state.exposureEnd : Math.max(1, record.burn_count ?? 1),
  }
}

function reconcile(state: Selection, { records, requestedId, angle, restore }: Extract<Action, { type: 'catalog' }>): Selection {
  const ids = new Set(records.map(record => record.id))
  const kept = records.find(item => item.id === (restore ? restore.selectedId : state.selectedId))
  const record = kept ?? (requestedId ? records.find(item => item.id === requestedId) : records[0])
  if (!record) return { ...initialSelection, showRecords: state.showRecords, recordLocked: state.recordLocked }
  if (!kept) return select(state, record, angle === undefined ? 0 : matchingBand(record, angle))

  // A refresh or saved workspace can refer to deleted bands, records, or frames.
  const source = restore ?? state
  const max = Math.max(1, record.burn_count ?? 1)
  const start = Math.min(source.exposureStart, max)
  const ccd = Math.min(source.ccd, Math.max(0, (record.ccd_count ?? 1) - 1))
  return {
    selectedId: record.id,
    priorityId: source.priorityId && ids.has(source.priorityId) ? source.priorityId : record.id,
    overlayIds: source.overlayIds.filter(id => ids.has(id)),
    rangeSelection: restore ? [] : state.rangeSelection.filter(id => ids.has(id)),
    multiMode: source.multiMode, recordLocked: source.recordLocked, showRecords: source.showRecords,
    mode: source.mode, line: source.line, ccd: restore || angle === undefined ? ccd : matchingBand(record, angle),
    exposureStart: start, exposureEnd: Math.max(start, Math.min(source.exposureEnd, max)),
  }
}

export function spectrumSelection(state: Selection, action: Action): Selection {
  switch (action.type) {
    case 'open': return { ...initialSelection, showRecords: state.showRecords, recordLocked: state.recordLocked }
    case 'catalog': return reconcile(state, action)
    case 'select': {
      if (state.recordLocked && action.record.id !== state.selectedId) return state
      const ccd = action.preserveBand && action.record.kind !== 'result'
        ? Math.min(state.ccd, Math.max(0, (action.record.ccd_count ?? 1) - 1))
        : matchingBand(action.record, action.angle)
      return select(state, action.record, ccd)
    }
    case 'overlay': {
      const { overlayIds, selectedId } = state
      const removing = overlayIds.includes(action.id)
      if (!selectedId || selectedId === action.id || (!removing && overlayIds.length >= 7)) return state
      return { ...state, rangeSelection: [], multiMode: 'multi',
        priorityId: removing && state.priorityId === action.id ? selectedId : state.priorityId,
        overlayIds: removing ? overlayIds.filter(id => id !== action.id) : [...overlayIds, action.id] }
    }
    case 'range': return { ...state, multiMode: 'multi', rangeSelection: action.ids }
    case 'loadMulti': return { ...state, priorityId: state.selectedId, rangeSelection: [],
      overlayIds: state.rangeSelection.length ? state.rangeSelection.filter(id => id !== state.selectedId) : state.overlayIds }
    case 'view': return { ...state, rangeSelection: [], multiMode: action.multi ? 'multi' : 'single',
      ...(!action.multi ? { overlayIds: [], priorityId: state.selectedId } : {}) }
    case 'priority': return { ...state, priorityId: action.id }
    case 'band': return { ...state, ccd: action.ccd }
    case 'line': return { ...state, line: action.line }
    case 'mode': return { ...state, mode: action.mode }
    case 'exposure': return { ...state, exposureStart: action.start, exposureEnd: action.end }
    case 'lock': return { ...state, recordLocked: action.locked }
    case 'list': return { ...state, showRecords: action.visible }
  }
}
