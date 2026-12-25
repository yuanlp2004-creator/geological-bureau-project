import { useCallback, useMemo, useState, type FormEvent, type ReactNode } from 'react'
import { api, type AnalysisOptions, type AnalysisSampleOption } from '../../api'
import { orderSelection } from '../../components/sampleOrder'
import type { LegacyOpened, OpenedSamples } from '../../components/OpenLegacyFile'
import { reportInvalidNumericInput } from '../../components/NumericInput'
import { useFormFeedback } from '../../components/FormFeedback'
import type { AnalysisPageSnapshot } from '../../stores/workbenchStore'
import { AnalysisRunForm } from './AnalysisRunForm'
import type { useAnalysisOptions } from './useAnalysisOptions'
import type { useAnalysisRunActions } from './useAnalysisRunActions'

type SetupOptions = {
  token: string
  currentMethodVersionId?: number | null
  options: AnalysisOptions | null
  loadOptions: ReturnType<typeof useAnalysisOptions>['loadOptions']
  busy: boolean
  canExecute: boolean
  ticket: ReturnType<typeof useAnalysisRunActions>['ticket']
  mutate: ReturnType<typeof useAnalysisRunActions>['mutate']
  onCreated: () => void
  onOpenSetup: () => void
  onToast: (message: string) => void
}

type Draft = NonNullable<AnalysisPageSnapshot['picker']>
const initialDraft: Draft = {
  sampleIds: [], name: '', profile: null,
  legacy: false, legacyIds: [], legacyMethod: null,
}

function legacyMethods(options: AnalysisOptions) {
  return options.method_versions.filter(item => item.calculation_profile === 'legacy_2_0_2')
}

function describeSelection(options: AnalysisOptions, draft: Draft) {
  if (draft.legacy) {
    const ids = new Set(draft.legacyIds)
    const records = options.legacy_sources.filter(item => ids.has(item.id))
    const files = new Set(records.map(item => item.source_sha256))
    const title = records[0]?.source_filename || records[0]?.sample_name || '旧样品'
    return {
      ids: draft.legacyIds, missing: records.length !== ids.size, mixed: false,
      method: legacyMethods(options).find(item => item.method_version_id === draft.legacyMethod),
      name: (files.size > 1 ? `${title} 等 ${files.size} 个文件` : title).slice(0, 120),
      profile: 'legacy_2_0_2' as const,
    }
  }
  const ids = new Set(draft.sampleIds)
  const samples = options.samples.filter(item => ids.has(item.id))
  const first = samples.find(item => item.id === draft.sampleIds[0])
  const tasks = new Set(samples.map(item => item.acquisition_task_id))
  const method = options.method_versions.find(item => item.method_version_id === first?.method_version_id)
  const title = first ? first.acquisition_task_name || first.sample_name || `任务 #${first.acquisition_task_id}` : ''
  return {
    ids: draft.sampleIds, missing: samples.length !== ids.size,
    mixed: samples.some(item => item.method_version_id !== first?.method_version_id),
    method, name: (tasks.size > 1 ? `${title} 等 ${tasks.size} 个任务` : title).slice(0, 120),
    profile: draft.profile ?? method?.calculation_profile ?? 'modern_v1',
  }
}

export function useAnalysisSetup({
  token, currentMethodVersionId, options, loadOptions, busy, canExecute, ticket, mutate, onCreated, onOpenSetup, onToast,
}: SetupOptions) {
  const [draft, setDraft] = useState<Draft>(initialDraft)
  const restoreDraft = useCallback((saved?: Draft) => { if (saved) setDraft(saved) }, [])
  const feedback = useFormFeedback()
  const change = (patch: Partial<Draft>) => {
    feedback.clear()
    setDraft(current => ({ ...current, ...patch }))
  }
  const selection = useMemo(() => options && describeSelection(options, draft), [options, draft])

  const toggleSamples = (samples: AnalysisSampleOption[]) => {
    const ids = new Set(samples.map(item => item.id))
    const selected = new Set(draft.sampleIds)
    if (samples.every(item => selected.has(item.id))) {
      change({ sampleIds: draft.sampleIds.filter(id => !ids.has(id)) })
      return
    }
    const version = samples[0].method_version_id
    if (options?.samples.some(item => selected.has(item.id) && item.method_version_id !== version)) {
      feedback.show('方法版本不同，已保留原选择。请先清空已选记录。', ['acquisition_sample_ids'])
      return
    }
    // Use the same persisted order for manual picks and file opens.
    const next = draft.sampleIds.filter(id => !ids.has(id))
    change({ sampleIds: orderSelection([...next, ...ids], options?.samples ?? []) })
  }

  const openSelection = async (input: Draft, selected: ReturnType<typeof describeSelection>, catalog = options) => {
    const { ids, method, profile } = selected
    const field = input.legacy ? 'record_ids' : 'acquisition_sample_ids'
    if (!ids.length) return feedback.show('请选择要分析的谱图', [field])
    if (ids.length > 200) return feedback.show('每批最多分析 200 条记录，请减少选择', [field])
    if (selected.missing) return feedback.show('部分记录已不可用，请清空后重新选择', [field])
    if (selected.mixed) return feedback.show('同一批谱图须使用同一方法版本', [field])
    if (!method) return feedback.show(input.legacy ? '请选择旧样品对应的方法版本' : '所选谱图的方法版本不可用', ['method_version_id'])
    feedback.clear()
    const valid = ticket()
    const created = await mutate(async () => {
      const sampleIds = input.legacy
        ? (await api.importLegacyAnalysisSources(token, [...ids], method.method_version_id)).sample_ids
        : ids
      if (!valid()) throw new Error('已离开样品分析')
      return api.createAnalysisRun(token, {
        name: input.legacy ? selected.name : input.name.trim() || selected.name,
        acquisition_sample_ids: sampleIds,
        ...(!input.legacy && catalog && { confirmed_capture_numbers: sampleIds.map(id => {
          const sample = catalog.samples.find(item => item.id === id)!
          return { sample_name: sample.sample_name, number_group: sample.number_group, number_position: sample.number_position }
        }) }),
        method_version_id: method.method_version_id,
        calculation_profile: profile,
        slow_mode: false,
      })
    }, '谱图已打开，方法版本和输入已锁定', undefined,
    error => feedback.report(error, '打开谱图失败', {
      analysis_samples_invalid: field, analysis_method_mismatch: field, analysis_sample_discarded: field,
      analysis_legacy_selection_invalid: field, analysis_legacy_repeat_ambiguous: field,
      analysis_legacy_method_required: 'method_version_id', analysis_legacy_geometry_mismatch: 'method_version_id',
    }))
    if (!created || !valid()) return false
    // A direct file open leaves an unfinished local selection intact.
    change(input.legacy ? { legacy: false, legacyIds: [], legacyMethod: null } : { name: '', sampleIds: [], profile: null })
    onCreated()
    if (input.legacy) {
      void loadOptions('after-import').catch(() => {
        if (valid()) onToast('谱图已打开，采集记录刷新失败，请在选谱时重试')
      })
    }
    return true
  }

  const create = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (busy || !selection || !reportInvalidNumericInput(event.currentTarget)) return
    if (!canExecute) return feedback.show('当前账户没有执行分析的权限')
    await openSelection(draft, selection)
  }

  const openSamples = async (result: OpenedSamples) => {
    if (!canExecute) return
    const valid = ticket()
    const next = await loadOptions('after-import')
    if (!valid() || !next) return
    const sampleIds = orderSelection(result.sample_ids, next.samples)
    const input = { ...initialDraft, sampleIds }
    const selected = describeSelection(next, input)
    if (selected.missing || selected.mixed || selected.method?.method_version_id !== result.method_version_id) {
      throw new Error('样品记录或采集方法版本不匹配，请核对工作文件')
    }
    change(input)
    if (!await openSelection(input, selected, next) && valid()) onOpenSetup()
    if (result.warning && valid()) onToast(result.warning)
  }

  const openLegacy = async (result: LegacyOpened) => {
    if (!canExecute) return
    const valid = ticket()
    const input = { ...draft, legacy: true, legacyIds: [] as number[], legacyMethod: null }
    change(input)
    let next
    try {
      next = await loadOptions('after-import')
    } catch {
      if (valid()) onOpenSetup()
      return
    }
    if (!valid() || !next) return
    const numbered = new Set(next.legacy_sources
      .filter(record => (record.sample_no ?? 0) > 0 && record.sample_name?.trim()).map(record => record.id))
    const legacyIds = result.record_ids.filter(id => numbered.has(id))
    const opened = { ...input, legacyIds }
    change(opened)
    const candidates = legacyMethods(next)
    const method = candidates.find(item => item.method_version_id === currentMethodVersionId)
      ?? (candidates.length === 1 ? candidates[0] : null)
    if (!legacyIds.length) {
      feedback.show('文件中没有可直接分析的已编号样品，请核对样号', ['record_ids'])
    } else if (method) {
      const ready = { ...opened, legacyMethod: method.method_version_id }
      change(ready)
      if (await openSelection(ready, describeSelection(next, ready))) return
    }
    if (valid()) onOpenSetup()
  }

  return {
    draft, restoreDraft, change, feedback, selection, create, toggleSamples, openLegacy, openSamples,
    pickerTitle: draft.legacy ? '选择旧样品' : '选择谱图',
    openPicker: () => { change({ legacy: false }); onOpenSetup() },
  }
}

type SetupPanelProps = {
  setup: ReturnType<typeof useAnalysisSetup>
  options: AnalysisOptions | null
  optionsStatus: ReactNode
  busy: boolean
  canExecute: boolean
}

export function AnalysisSetup({ setup, options, optionsStatus, busy, canExecute }: SetupPanelProps) {
  return <>
    {optionsStatus}
    {options && setup.selection && <AnalysisRunForm
      setup={setup} options={options} selection={setup.selection} busy={busy} canExecute={canExecute}
    />}
  </>
}
