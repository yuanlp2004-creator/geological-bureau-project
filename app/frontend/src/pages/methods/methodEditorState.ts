import type { MethodConditions, MethodRecord } from '../../api/methods'

type Turns = MethodConditions['angle_exposures']
export type DraftBaseline = { key: string; mode: MethodConditions['exposure_mode']; revision: number; turns?: Turns }

function mergeLineAssignments(draft: Turns, previous: Turns, current: Turns): Turns {
  const oldIds = new Set(previous.flatMap(turn => turn.line_ids ?? []))
  const newIds = new Set(current.flatMap(turn => turn.line_ids ?? []))
  return draft.map(turn => {
    if (!turn.line_ids) return turn
    const saved = current.find(item => item.angle_deg === turn.angle_deg)
    const retained = turn.line_ids.filter(id => !oldIds.has(id) || newIds.has(id))
    const added = saved?.line_ids?.filter(id => !oldIds.has(id)) ?? []
    return { ...turn, line_ids: [...retained, ...added] }
  })
}

// A line-only save can change an inferred exposure mode. Retain every local field,
// including an explicitly changed mode, unless the operator discarded the draft.
export function rebaseConditions(
  draft: MethodConditions | null, baseline: MethodConditions | null,
  previous: DraftBaseline | null, next: DraftBaseline
) {
  if (!previous || previous.key !== next.key || previous.revision !== next.revision)
    return baseline ? structuredClone(baseline) : null
  if (draft && previous.turns && next.turns && previous.turns !== next.turns) {
    const ids = (turns: Turns) => JSON.stringify(turns.map(turn => turn.line_ids))
    if (ids(previous.turns) !== ids(next.turns)) {
      draft = { ...draft, angle_exposures: mergeLineAssignments(draft.angle_exposures, previous.turns, next.turns) }
    }
  }
  if (draft && baseline && previous.mode !== next.mode && draft.exposure_mode === previous.mode)
    return { ...draft, exposure_mode: next.mode }
  return draft
}

export function turnRanges(turns: Turns, frames: number, baseline: MethodConditions | null): Turns {
  // 起止帧没有独立输入框。同角度、同采样次数沿用原范围，包括改动后又还原的情形。
  return turns.map(turn => {
    const saved = baseline?.frame_count === frames
      ? baseline.angle_exposures.find(row => row.angle_deg === turn.angle_deg) : undefined
    return { ...turn, start_frame: saved?.start_frame ?? 1, end_frame: saved?.end_frame ?? frames }
  })
}

// Imported files add options. Replacing a known record here could reset a dirty editor.
export function appendImportedMethods(current: MethodRecord[], incoming: MethodRecord[]) {
  const known = new Set(current.map(method => method.id))
  return [...current, ...incoming.filter(method => method.status !== 'deleted' && !known.has(method.id))]
}
