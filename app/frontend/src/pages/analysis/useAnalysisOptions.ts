import { useCallback, useLayoutEffect, useRef, useState } from 'react'
import { api, type AnalysisOptions } from '../../api'

type OptionsState = {
  data: AnalysisOptions | null
  error: string | null
}

const emptyOptions: OptionsState = { data: null, error: null }
type OutputDefaults = NonNullable<AnalysisOptions['intensity_output_defaults']>

export function useAnalysisOptions(token: string) {
  const [state, setState] = useState<OptionsState>(emptyOptions)
  const cached = useRef<AnalysisOptions | null>(null)
  const pending = useRef<Promise<AnalysisOptions | null> | null>(null)
  const savedDefaults = useRef<{ value: OutputDefaults } | null>(null)
  const mounted = useRef(false)

  useLayoutEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      pending.current = null
    }
  }, [])

  const loadOptions = useCallback((mode: 'cached' | 'refresh' | 'after-import' = 'cached') => {
    if (!mounted.current) return Promise.resolve(null)
    if (mode !== 'after-import' && pending.current) return pending.current
    if (mode === 'cached' && cached.current) return Promise.resolve(cached.current)
    if (mode === 'after-import') cached.current = null
    setState({ data: cached.current, error: null })
    const defaultsAtStart = savedDefaults.current
    const request = api.analysisOptions(token).then(next => {
      if (pending.current !== request) return null
      const latest = savedDefaults.current
      const data = latest && latest !== defaultsAtStart ? { ...next, intensity_output_defaults: latest.value } : next
      cached.current = data
      setState({ data, error: null })
      return data
    }).catch(error => {
      if (pending.current !== request) return null
      setState({ data: cached.current, error: error instanceof Error ? error.message : '无法读取分析选项' })
      throw error
    }).finally(() => {
      if (pending.current === request) pending.current = null
    })
    pending.current = request
    return request
  }, [token])

  const saveOutputDefaults = (defaults: OutputDefaults) => {
    if (!mounted.current) return
    savedDefaults.current = { value: defaults }
    if (!cached.current) return
    cached.current = { ...cached.current, intensity_output_defaults: defaults }
    setState({ data: cached.current, error: null })
  }

  return { ...state, loadOptions, saveOutputDefaults }
}
