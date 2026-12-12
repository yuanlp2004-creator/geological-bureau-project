import { useMemo, useState, type FormEvent, type ReactNode } from 'react'
import { api, type AnalysisOptions } from '../../api'
import type { LegacyOpened } from '../../components/OpenLegacyFile'
import { reportInvalidNumericInput } from '../../components/NumericInput'
import { FormFeedback, useFormFeedback } from '../../components/FormFeedback'
import { FormDisclosure } from '../../layout/TaskLayout'
import { AnalysisRunForm } from './AnalysisRunForm'
import type { useAnalysisOptions } from './useAnalysisOptions'
import type { useAnalysisRunActions } from './useAnalysisRunActions'

type SetupOptions = {
  token: string
  options: AnalysisOptions | null
  loadOptions: ReturnType<typeof useAnalysisOptions>['loadOptions']
  busy: boolean
  setBusy: (busy: boolean) => void
  canExecute: boolean
  ticket: ReturnType<typeof useAnalysisRunActions>['ticket']
  mutate: ReturnType<typeof useAnalysisRunActions>['mutate']
  onCreated: () => void
  onOpenSetup: () => void
  onToast: (message: string) => void
}

export function useAnalysisSetup({
  token, options, loadOptions, busy, setBusy, canExecute, ticket, mutate, onCreated, onOpenSetup, onToast,
}: SetupOptions) {
  const [openedLegacy, setOpenedLegacy] = useState(0)
  const [legacyIds, setLegacyIds] = useState<number[]>([])
  const [legacyMethod, setLegacyMethod] = useState<number | null>(null)
  const [sampleIds, setSampleIds] = useState<number[]>([])
  const [name, setName] = useState('定量与曲线分析')
  const [profile, setProfile] = useState<'legacy_2_0_2' | 'modern_v1'>('modern_v1')
  const [slowMode, setSlowMode] = useState(true)
  const [timeout, setTimeout] = useState(300)
  const createFeedback = useFormFeedback()
  const legacyFeedback = useFormFeedback()

  const grouped = useMemo(() => {
    const groups = new Map<number, AnalysisOptions['samples']>()
    for (const sample of options?.samples ?? []) {
      const group = groups.get(sample.acquisition_task_id)
      if (group) group.push(sample)
      else groups.set(sample.acquisition_task_id, [sample])
    }
    return [...groups.values()]
  }, [options])

  const create = async (event: FormEvent) => {
    event.preventDefault()
    if (busy || !options) return
    if (!canExecute) return createFeedback.show('当前账户没有执行分析的权限')
    if (!reportInvalidNumericInput(event.currentTarget)) return
    if (!sampleIds.length) return createFeedback.show('请选择要分析的采集记录', ['acquisition_sample_ids'])
    createFeedback.clear()
    const methodVersionId = options.samples.find((sample) => sampleIds.includes(sample.id))?.method_version_id
    const created = await mutate(
      () =>
        api.createAnalysisRun(token, {
          name,
          acquisition_sample_ids: sampleIds,
          method_version_id: methodVersionId,
          calculation_profile: profile,
          slow_mode: slowMode,
          intervention_timeout_seconds: timeout
        }),
      '分析运行已建立，输入哈希和方法版本已锁定', undefined,
      error => createFeedback.report(error, '建立分析运行失败', {
        analysis_samples_invalid: 'acquisition_sample_ids', analysis_method_mismatch: 'acquisition_sample_ids',
      })
    )
    if (created) onCreated()
  }

  const importLegacy = async (ids = legacyIds, method = legacyMethod) => {
    if (!canExecute || busy || !method || !ids.length) return
    const valid = ticket()
    legacyFeedback.clear()
    setBusy(true)
    try {
      const result = await api.importLegacyAnalysisSources(token, ids, method)
      if (!valid()) return
      setSampleIds(result.sample_ids)
      setProfile('legacy_2_0_2')
      const next = await loadOptions('after-import')
      if (valid() && next) onToast('旧样品已按确切方法适配，请建立分析运行；源文件保持只读')
    } catch (error) {
      if (valid()) legacyFeedback.report(error, '旧样品适配失败', {
        analysis_legacy_selection_invalid: 'record_ids', analysis_legacy_method_required: 'method_version_id',
      })
    } finally {
      if (valid()) setBusy(false)
    }
  }

  const openLegacy = async (result: LegacyOpened) => {
    const valid = ticket()
    const ids = result.records?.filter(record => record.sample_no > 0 && Boolean(record.sample_name?.trim())).map(record => record.id) ?? result.record_ids
    setLegacyIds(ids)
    if (!ids.length) {
      setOpenedLegacy(value => value + 1)
      onToast('文件已保存，但没有可直接分析的已编号样品，请核对样号')
      return
    }
    if (!canExecute) return
    onOpenSetup()
    try {
      const next = await loadOptions('after-import')
      if (!valid() || !next) return
      const candidates = next.method_versions.filter(method => method.calculation_profile === 'legacy_2_0_2')
      const method = candidates.find(method => method.method_version_id === legacyMethod) ?? (candidates.length === 1 ? candidates[0] : null)
      if (!method) {
        setOpenedLegacy(value => value + 1)
        onToast('文件已保存，请选择对应方法，随后自动接入分析')
        return
      }
      const adapted = await api.importLegacyAnalysisSources(token, ids, method.method_version_id)
      if (!valid()) return
      setLegacyMethod(method.method_version_id)
      setSampleIds(adapted.sample_ids)
      setProfile('legacy_2_0_2')
      const refreshed = await loadOptions('after-import')
      if (valid() && refreshed) onToast('旧样品已打开并接入准备分析')
    } catch (error) {
      if (!valid()) return
      setOpenedLegacy(value => value + 1)
      throw error
    }
  }

  const toggleSample = (id: number, methodVersionId: number) => {
    setSampleIds((current) =>
      current.includes(id)
        ? current.filter((value) => value !== id)
        : [
          ...current.filter(
            (value) => options?.samples.find((item) => item.id === value)?.method_version_id === methodVersionId
          ),
          id
        ]
    )
  }

  return {
    openedLegacy, legacyIds, setLegacyIds, legacyMethod, setLegacyMethod, importLegacy, openLegacy,
    createFeedback, legacyFeedback, create, name, setName, profile, setProfile, timeout, setTimeout, slowMode, setSlowMode,
    grouped, sampleIds, toggleSample,
  }
}

type SetupPanelProps = {
  setup: ReturnType<typeof useAnalysisSetup>
  options: AnalysisOptions | null
  optionsStatus: ReactNode
  hasRuns: boolean
  runId?: number
  busy: boolean
  canExecute: boolean
  refreshOnOpen: boolean
  refreshOptions: () => void
}

export function AnalysisSetup({
  setup, options, optionsStatus, hasRuns, runId, busy, canExecute, refreshOnOpen, refreshOptions,
}: SetupPanelProps) {
  const {
    openedLegacy, legacyIds, setLegacyIds, legacyMethod, setLegacyMethod, importLegacy,
    createFeedback, legacyFeedback, create, name, setName, profile, setProfile, timeout, setTimeout, slowMode, setSlowMode,
    grouped, sampleIds, toggleSample,
  } = setup
  return (
    <div className="analysis-setup" onClickCapture={(event) => {
      const toggle = event.target instanceof Element ? event.target.closest('button.disclosure-toggle') : null
      if (!toggle || toggle.getAttribute('aria-expanded') !== 'false') return
      // The anchored forms share one area; closing a form retains its mounted draft.
      event.currentTarget.querySelectorAll<HTMLButtonElement>('button.disclosure-toggle[aria-expanded="true"]')
        .forEach((other) => { if (other !== toggle) other.click() })
      if (refreshOnOpen) refreshOptions()
    }}>
      <FormDisclosure title="旧 CDT/CMT 再分析" hasItems={!openedLegacy} objectKey={openedLegacy ? `opened-${openedLegacy}` : runId}>
        {optionsStatus}
        {options && <section className="surface analysis-legacy-import" onChangeCapture={legacyFeedback.clear}>
          <FormFeedback feedback={legacyFeedback} />
          <p>打开样品文件，选择对应的已保存兼容算法方法；完整重复组校验通过后自动接入分析。</p>
          <select
            {...legacyFeedback.field('method_version_id')}
            aria-label="旧样品分析方法"
            value={legacyMethod ?? ''}
            onChange={(event) => {
              const method = Number(event.target.value) || null
              setLegacyMethod(method)
              if (method && legacyIds.length) void importLegacy(legacyIds, method)
            }}
          >
            <option value="">选择确切方法版本</option>
            {options?.method_versions
              .filter((method) => method.calculation_profile === 'legacy_2_0_2')
              .map((method) => (
                <option key={method.method_version_id} value={method.method_version_id}>
                  {method.name} v{method.version}
                </option>
              ))}
          </select>
          <div className="analysis-legacy-list">
            <select
              {...legacyFeedback.field('record_ids')}
              multiple
              size={Math.min(6, Math.max(2, options?.legacy_sources?.length ?? 0))}
              aria-label="旧样品记录"
              value={legacyIds.map(String)}
              onChange={(event) =>
                setLegacyIds(Array.from(event.target.selectedOptions, (option) => Number(option.value)))
              }
            >
              {options?.legacy_sources?.map((source) => (
                <option key={source.id} value={source.id}>
                  {source.format.toUpperCase()} #{source.id} · {source.sample_name} · 样号 {source.sample_no}
                </option>
              ))}
            </select>
          </div>
          <button
            className="primary-button"
            disabled={!canExecute || busy || !legacyMethod || !legacyIds.length}
            onClick={() => void importLegacy()}
          >
            适配所选旧样品
          </button>
        </section>}
      </FormDisclosure>
      <FormDisclosure
        title="建立分析运行"
        hasItems={hasRuns}
        objectKey={runId}
      >
        {optionsStatus}
        {options && <AnalysisRunForm
          feedback={createFeedback}
          create={create}
          name={name}
          setName={setName}
          profile={profile}
          setProfile={setProfile}
          timeout={timeout}
          setTimeout={setTimeout}
          slowMode={slowMode}
          setSlowMode={setSlowMode}
          grouped={grouped}
          sampleIds={sampleIds}
          toggleSample={toggleSample}
          busy={busy}
          canExecute={canExecute}
        />}
      </FormDisclosure>
    </div>
  )
}
