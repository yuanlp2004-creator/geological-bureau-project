import { createContext, useContext, useLayoutEffect } from 'react'

export const spectroscopyModes = [
  { page: 'dispersion', label: '色散摄谱' },
  { page: 'evaporation-acquisition', label: '蒸发摄谱' },
  { page: 'sample-acquisition', label: '样品摄谱' }
] as const

export type SpectroscopyMode = typeof spectroscopyModes[number]['page']

export const SpectroscopySession = createContext<((mode: SpectroscopyMode, reason: string | null) => void) | null>(null)

/** Only the presentation session is shared; each domain retains its own task and commands. */
export function useSpectroscopySession(mode: SpectroscopyMode, reason: string | null) {
  const report = useContext(SpectroscopySession)
  useLayoutEffect(() => {
    report?.(mode, reason)
    return () => report?.(mode, null)
  }, [report, mode, reason])
  return report !== null
}
