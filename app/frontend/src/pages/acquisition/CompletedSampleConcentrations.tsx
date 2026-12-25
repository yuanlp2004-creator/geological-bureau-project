import { useEffect, useState } from 'react'
import type { AcquisitionSample } from '../../api/acquisition'
import { request } from '../../api/client'
import type { CompletedSampleConcentrations as Result } from '../../api/coreResponses.generated'
import { ConcentrationValues } from '../../components/ConcentrationValues'

export function CompletedSampleConcentrations({ token, sample, name, inherited }: {
  token: string; sample: AcquisitionSample; name: string; inherited: boolean
}) {
  const [result, setResult] = useState<Result | string>()
  const { id, task_id, repeat_index } = sample
  useEffect(() => {
    const abort = new AbortController()
    void request<Result>(`/api/v1/analyses/completed-samples/${id}/concentrations`, {
      headers: { Authorization: `Bearer ${token}` }, signal: abort.signal,
    }).then(data => {
      if (abort.signal.aborted) return
      if (data.sample_id !== id || data.task_id !== task_id || data.repeat_index !== repeat_index) {
        setResult('含量结果与样品不匹配')
      } else setResult(data)
    }).catch(error => {
      if (!abort.signal.aborted) setResult(error instanceof Error ? error.message : '读取样品含量失败')
    })
    return () => abort.abort()
  }, [token, id, task_id, repeat_index])
  return <section className="spectrum-concentration-panel capture-concentrations" aria-label="已完成样品含量" aria-live="polite">
    <header title={`${name} · 第 ${repeat_index + 1} 次检测，按保存的谱线位置计算，正式结果以样品分析为准`}>
      {name} · 第 {repeat_index + 1} 次{inherited && ' · 已沿用校正'}
    </header>
    {!result ? <span>正在计算含量…</span> : typeof result === 'string'
      ? <span className="spectrum-concentration-error">{result}</span>
      : <ConcentrationValues preview={result} byWavelength />}
  </section>
}
