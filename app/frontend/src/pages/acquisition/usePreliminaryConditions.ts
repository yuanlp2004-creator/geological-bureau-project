import { useCallback, useRef, useState } from 'react'
import type { PreliminaryConditions } from '../../api/system'
import { isAcquisitionTask, type CaptureTask } from './captureWorkflow'

export function usePreliminaryConditions() {
  const loaded = useRef(false)
  const [conditions, setConditions] = useState<PreliminaryConditions>({
    pre_excitation_seconds: 1, sampling_period_seconds: 1, frame_count: 20, dark_frame_count: 8
  })
  const [saveConditions, onSaveConditions] = useState(false)
  const initialize = useCallback((saved?: PreliminaryConditions) => {
    if (!loaded.current && saved) {
      loaded.current = true
      setConditions(saved)
    }
  }, [])
  return {
    initialize,
    async open(current: CaptureTask | undefined | null, read: () => Promise<PreliminaryConditions | undefined>) {
      if (current?.capture_turn) {
        setConditions({
          pre_excitation_seconds: current.pre_excitation_seconds,
          sampling_period_seconds: current.sampling_period_seconds,
          frame_count: isAcquisitionTask(current) ? current.burn_frame_count : current.frame_count,
          dark_frame_count: current.dark_frame_count
        })
      } else if (!loaded.current) {
        initialize(await read())
        loaded.current = true
      }
    },
    reset() {
      loaded.current = false
      onSaveConditions(false)
    },
    fields: {
      conditions, saveConditions, onSaveConditions,
      onCondition(key: keyof PreliminaryConditions, value: number) {
        setConditions(current => ({ ...current, [key]: value }))
      }
    },
    payload: (name: string) => ({ name, ...conditions, save_conditions: saveConditions })
  }
}
