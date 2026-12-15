import { useEffect, useLayoutEffect, useRef, useState, type Dispatch, type SetStateAction } from 'react'
import { bandSeries, completedBand, isAcquisitionTask, type CaptureTask } from './captureWorkflow'

// The sequence poll returns only the last active turn. Earlier turns may still be cached as
// drafts with a refreshed status but no samples. Load their actual results for band review.
export function useCompletedBandTurns<T extends CaptureTask>(token: string, task: T | null | undefined,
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

// The next band's unsaved name belongs to the whole series, not to the spectrum being inspected.
function useNextBandName(task?: CaptureTask | null) {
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
function useContinuousBandOverride() {
  const last = useRef<{ group: string; name: string } | undefined>(undefined)
  return (target: CaptureTask, continuous: boolean, edited: string | undefined, retrySource?: CaptureTask | null) => {
    const group = target.capture_turn?.group
    const previous = last.current
    const name = continuous && previous && previous.group === retrySource?.capture_turn?.group ? previous.name : edited
    last.current = group && continuous && name !== undefined && target.capture_turns?.every(turn => turn.status === 'draft')
      ? { group, name } : undefined
    return name
  }
}

function storedBandName(task: CaptureTask) {
  return isAcquisitionTask(task) ? task.excitation_condition.band_name : task.condition.band_name
}

export function usePreliminaryBand(task: CaptureTask | null | undefined, canContinue: boolean, canWrite: boolean) {
  const [drafts, setDrafts] = useState<Record<number, string>>({})
  const next = useNextBandName(task)
  const continuousOverride = useContinuousBandOverride()
  const draftName = (target: CaptureTask) => {
    const stored = storedBandName(target)
    return drafts[target.id] ?? (typeof stored === 'string' ? stored : '')
  }
  return {
    name: next.name.trim(),
    clear: next.clear,
    override(target: CaptureTask, continuous: boolean, retry: boolean) {
      if (!canWrite || target.status !== 'draft') return
      const name = draftName(target)
      return continuousOverride(target, continuous, name === storedBandName(target) ? undefined : name, retry ? task : null)
    },
    input(label: string, busy: boolean, enabled: boolean, savedName: string) {
      return <PreliminaryBandInput label={label} ready={canContinue && !busy}
        editable={!busy && enabled && canWrite && (canContinue || task?.status === 'draft')}
        value={canContinue ? next.name : task?.status === 'draft' && canWrite ? draftName(task) : savedName}
        onChange={name => {
          if (canContinue) next.change(name)
          else if (task) setDrafts(current => ({ ...current, [task.id]: name }))
        }} />
    }
  }
}

function PreliminaryBandInput({ label, editable, value, onChange, ready }: {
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
