import type { MethodConditions, MethodRecord } from '../../api/methods'

export type DraftBaseline = { key: string; mode: MethodConditions['exposure_mode']; revision: number }

// A line-only save can change an inferred exposure mode. Retain every local field,
// including an explicitly changed mode, unless the operator discarded the draft.
export function rebaseConditions(
  draft: MethodConditions | null, baseline: MethodConditions | null,
  previous: DraftBaseline | null, next: DraftBaseline
) {
  if (!previous || previous.key !== next.key || previous.revision !== next.revision)
    return baseline ? structuredClone(baseline) : null
  if (draft && baseline && previous.mode !== next.mode && draft.exposure_mode === previous.mode)
    return { ...draft, exposure_mode: next.mode }
  return draft
}

export function savedConditions(conditions: MethodConditions, edited: boolean) {
  if (!edited) return undefined
  return {
    ...conditions,
    angle_exposures: conditions.angle_exposures.map(angle => ({ ...angle, start_frame: 1, end_frame: conditions.frame_count }))
  }
}

// Imported files add options. Replacing a known record here could reset a dirty editor.
export function appendImportedMethods(current: MethodRecord[], incoming: MethodRecord[]) {
  const known = new Set(current.map(method => method.id))
  return [...current, ...incoming.filter(method => method.status !== 'deleted' && !known.has(method.id))]
}
