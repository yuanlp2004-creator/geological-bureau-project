import { useEffect, useLayoutEffect, useRef, useState, type Dispatch, type SetStateAction } from 'react'
import type { CaptureTurn, CaptureTurnPage } from '../../api/acquisition'

type BandTask = {
  id: number
  status: string
  active_capture_id?: number
  capture_turn?: CaptureTurn
  capture_turns?: CaptureTurnPage[]
  device_profile_id: number
  profile: { transport: string }
  method_id: number | null
  method_version: number | null
  ccd_layout_id: number
}

// Multiple exposures can have identical names, while one exposure can span many turns.
export function bandSeries(task?: BandTask | null) {
  const turn = task?.capture_turn
  return typeof turn?.band_series === 'string' ? turn.band_series : turn?.group
}

export function completedBand(task?: BandTask | null) {
  return Boolean(task?.capture_turn?.group && task.status === 'completed' && task.active_capture_id == null
    && task.capture_turns?.length && task.capture_turns.every(turn => turn.status === 'completed'))
}

// The sequence poll returns only the last active turn. Earlier turns may still be cached as
// drafts with a refreshed status but no samples. Load their actual results for band review.
export function useCompletedBandTurns<T extends BandTask>(token: string, task: T | null | undefined,
  read: (token: string, id: number) => Promise<T>, setTasks: Dispatch<SetStateAction<T[]>>, onToast: (text: string) => void) {
  const group = completedBand(task) ? task?.capture_turn?.group : undefined
  useEffect(() => {
    if (!group || !task?.capture_turn?.multiple) return
    let live = true
    const ids = task.capture_turns?.filter(turn => turn.id !== task.id).map(turn => turn.id) ?? []
    void Promise.all(ids.map(id => read(token, id))).then(results => {
      if (live) setTasks(current => {
        if (!current.some(item => item.capture_turn?.group === group)) return current
        const fresh = results.filter(item => item.capture_turn?.group === group && completedBand(item))
        return [...current.filter(item => !fresh.some(turn => turn.id === item.id)), ...fresh].sort((a, b) => b.id - a.id)
      })
    }).catch(error => { if (live) onToast(error instanceof Error ? error.message : '读取其他转角结果失败') })
    return () => { live = false }
  }, [token, group, read, setTasks, onToast])
}

export function sameCaptureSetup(task: BandTask, draft: BandTask) {
  return draft.status === 'draft' && draft.device_profile_id === task.device_profile_id
    && draft.profile.transport === task.profile.transport && draft.ccd_layout_id === task.ccd_layout_id
    && draft.method_id === task.method_id && draft.method_version === task.method_version
}

// Only fetch a different turn when the operator explicitly used “仅摄本转角”.
export async function prepareBandTurn<T extends BandTask>(source: T, first: T, singleTurn: boolean,
  read: (id: number) => Promise<T>) {
  if (!singleTurn || !source.capture_turn?.multiple) return first
  const turn = first.capture_turns?.find(item => item.turn_index === source.capture_turn?.turn_index)
  if (!turn) throw new Error('无法确定所选转角，请重新核对摄谱任务')
  return turn.id === first.id ? first : read(turn.id)
}

// The next band's unsaved name belongs to the whole series, not to the spectrum being inspected.
export function useNextBandName(task?: BandTask | null) {
  const key = bandSeries(task)
  const [pending, setPending] = useState<{ key?: string; name: string }>()
  return {
    name: key && key === pending?.key ? pending.name : '',
    change: (name: string) => setPending({ key, name }),
    clear: () => setPending(undefined)
  }
}

// On interruption the server has only applied the shared input to turns that already started.
// Replay that explicit input on a direct retry, but preserve individually named turns.
export function useContinuousBandOverride() {
  const last = useRef<{ group: string; name: string } | undefined>(undefined)
  return (target: BandTask, continuous: boolean, edited: string | undefined, retrySource?: BandTask | null) => {
    const group = target.capture_turn?.group
    const previous = last.current
    const name = continuous && previous && previous.group === retrySource?.capture_turn?.group ? previous.name : edited
    last.current = group && continuous && name !== undefined && target.capture_turns?.every(turn => turn.status === 'draft')
      ? { group, name } : undefined
    return name
  }
}

export function PreliminaryBandInput({ label, editable, value, onChange, ready }: {
  label: string
  editable: boolean
  value: string
  onChange: (name: string) => void
  ready: boolean
}) {
  const input = useRef<HTMLInputElement>(null)
  useLayoutEffect(() => {
    if (!ready || !input.current?.getClientRects().length || document.querySelector('dialog[open],[aria-modal=true]')) return
    const focused = document.activeElement
    if (focused === document.body || focused?.closest('.spectroscopy-controls')) input.current.focus({ preventScroll: true })
  }, [ready])
  return <input ref={input} aria-label={label} maxLength={100} title="本次摄谱的谱带名称，可留空" readOnly={!editable}
    value={value} onChange={event => onChange(event.currentTarget.value)}
    onKeyDown={event => {
      if (event.key !== 'Enter' || event.nativeEvent.isComposing || event.keyCode === 229 || !editable) return
      event.preventDefault()
      event.currentTarget.closest('.legacy-capture-desk')?.querySelector<HTMLButtonElement>('[data-command=start]:enabled')
        ?.focus({ preventScroll: true })
    }} />
}
