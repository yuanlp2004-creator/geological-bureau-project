import { useCallback, useLayoutEffect, useRef } from 'react'

type IsCurrent = () => boolean

export type SettledSpectrumRequest = { query: string; isCurrent: IsCurrent }

export function useSpectrumRequest(key: string, isSessionCurrent: IsCurrent) {
  const current = useRef<symbol | null>(null)
  const invalidate = useCallback(() => { current.current = null }, [])
  useLayoutEffect(() => invalidate, [key, invalidate])

  const begin = useCallback((): IsCurrent => {
    const request = Symbol()
    current.current = request
    return () => current.current === request && isSessionCurrent()
  }, [isSessionCurrent])

  return { begin, invalidate }
}
