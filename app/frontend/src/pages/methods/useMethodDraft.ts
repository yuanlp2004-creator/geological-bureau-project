import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { MethodConditions, MethodValidationIssue } from '../../api'
import type { MethodEdits } from '../../api/methods'
import { roundHalfEven } from '../../components/legacyObservation'
import { reportInvalidNumericInput } from '../../components/NumericInput'
import { methodFormIsDirty, type DirtyGuard, type RegisterDirtyGuard } from '../../layout/navigationGuard'
import { methodExposureMode } from './spectralLineDraft'
import type { LineEditorHandle } from './SpectralLinesPanel'
import { describeLineIssue, lineIssueIndex, methodValidationIssues } from './methodValidation'
import { rebaseConditions, turnRanges, type DraftBaseline } from './methodEditorState'
import type { useMethodLibrary } from './useMethodLibrary'

const unsavedLineReason = '谱线有未保存的修改，确定放弃并继续？'
const invalidNumber = '[data-numeric-input]:invalid:not(:disabled):not([data-observation-input])'

export function useMethodDraft(
  library: ReturnType<typeof useMethodLibrary>, registerDirtyGuard: RegisterDirtyGuard,
  onToast: (message: string) => void
) {
  const { selected, selectedId, selectedVersion, selectedLineId, options, editorSection, chooseSection, setAllowAutoRequests } = library
  const [conditions, setConditions] = useState<MethodConditions | null>(null)
  const [draftMethodId, setDraftMethodId] = useState<number | null>(null)
  const [composer, setComposer] = useState<'create' | 'copy' | null>(null)
  const [composerName, setComposerName] = useState('')
  const [lineDirty, setLineDirty] = useState(false)
  const [invalidConditions, setInvalidConditions] = useState(false)
  const [invalidLine, setInvalidLine] = useState(false)
  const editor = useRef<HTMLElement>(null)
  const lineEditor = useRef<LineEditorHandle>(null)
  const [lineEditorRevision, setLineEditorRevision] = useState(0)
  const [saveError, setSaveError] = useState<{ message: string; issues: MethodValidationIssue[] } | null>(null)
  const storedIssues = selectedVersion?.validation_errors ?? []
  const issues = saveError?.issues.length ? saveError.issues : storedIssues
  const conditionProblem = selectedVersion && (
    !selectedVersion.conditions || !Array.isArray(selectedVersion.conditions.selected_ccds) ||
    !Array.isArray(selectedVersion.conditions.angle_exposures)
  ) ? '该方法缺少完整的 CCD 选择或转角配置，请选择其他完整方法，或重新导入原方法。' : null
  const baseline = useMemo(() => selectedVersion && !conditionProblem ? {
    ...selectedVersion.conditions, exposure_mode: methodExposureMode(selectedVersion.conditions, selectedVersion.lines)
  } : null, [selectedVersion, conditionProblem])
  const edited = methodFormIsDirty(draftMethodId === selected?.id ? conditions : null, baseline, null, '')
  const formDirty = edited || invalidConditions || methodFormIsDirty(null, null, composer, composerName)
  const localEdits = edited || invalidConditions || lineDirty || invalidLine
  const unsaved = selectedVersion?.state === 'draft' || localEdits

  // NumericInput 会保留还不能转换成数字的原文，这类输入也需要跟随页签保留。
  const trackInvalidNumbers = useCallback(() => {
    setInvalidConditions(Boolean(editor.current?.querySelector(`.method-condition-fields ${invalidNumber}`)))
    setInvalidLine(Boolean(editor.current?.querySelector(`.spectral-editor-surface ${invalidNumber}`)))
  }, [])
  useLayoutEffect(() => { setInvalidLine(false) }, [selectedLineId])

  // 旧方法的曝光模式可由逐线区间推断。只保存谱线时，不能用推断结果重置其他条件。
  // 单条增删会同步改写 line_ids，成员变化单独合并，不丢弃其余在编参数。
  const draftBaseline = JSON.stringify([selected?.id, selectedVersion?.conditions],
    (key, value) => key === 'line_ids' ? undefined : value)
  const previousDraftBaseline = useRef<DraftBaseline | null>(null)
  useLayoutEffect(() => {
    const previous = previousDraftBaseline.current
    const next = { key: draftBaseline, mode: baseline?.exposure_mode, revision: lineEditorRevision,
      turns: baseline?.angle_exposures }
    previousDraftBaseline.current = next
    setConditions(draft => rebaseConditions(draft, baseline, previous, next))
    setDraftMethodId(selectedId)
  }, [draftBaseline, baseline, lineEditorRevision, selectedId])

  const readDirtyGuard: DirtyGuard = useCallback(() => {
    if (!formDirty && !lineDirty && !invalidLine) return null
    const reason = formDirty && (lineDirty || invalidLine) ? '方法表单和谱线有未保存的修改，确定放弃并继续？'
      : formDirty ? '方法表单有未保存的修改，确定放弃并继续？' : unsavedLineReason
    return { reason }
  }, [formDirty, lineDirty, invalidLine])
  useLayoutEffect(() => registerDirtyGuard(readDirtyGuard), [readDirtyGuard, registerDirtyGuard])

  const clearLocalEdits = () => {
    setLineDirty(false)
    setInvalidConditions(false)
    setInvalidLine(false)
    setLineEditorRevision(value => value + 1)
    setComposer(null)
    setComposerName('')
    setSaveError(null)
  }

  useEffect(() => setSaveError(null), [selectedId, selectedVersion?.id, conditions])

  const setCondition = <K extends keyof MethodConditions>(key: K, value: MethodConditions[K]) => {
    setAllowAutoRequests(true)
    // 数字框失焦也会提交当前值。仅在真正改动时联动实际基线、空白次数和存储范围。
    setConditions((previous) => (previous && previous[key] !== value ? { ...previous, [key]: value,
      ...(key === 'sampling_period_seconds'
        ? { dark_frame_count: roundHalfEven((options?.dark_round_time_seconds ?? 8) / Number(value)) } : {}),
      ...(key === 'frame_count' ? { angle_exposures: turnRanges(previous.angle_exposures, Number(value), baseline) } : {}),
      ...(key === 'angle_exposures'
        ? { angle_exposures: turnRanges(value as MethodConditions['angle_exposures'], previous.frame_count, baseline) } : {}),
      ...(key === 'reference_wavelength_nm' ? { actual_reference_wavelength_nm: value as number } : {}) } : previous))
  }
  const hasIssue = (field: string) =>
    issues.some(
      (issue) => issue.field === field || issue.field.startsWith(`${field}.`) || issue.field.startsWith(`${field}[`)
    )

  const collectEdits = (): MethodEdits | null => {
    if (!selected || !conditions || draftMethodId !== selected.id) return null
    const invalid = editor.current?.querySelector(`:is(.method-condition-fields, .spectral-editor-surface) ${invalidNumber}`)
    if (invalid) {
      const section = invalid.closest('.spectral-workbench') ? 'lines' : 'conditions'
      chooseSection(section)
      const focus = () => reportInvalidNumericInput(invalid.closest('.method-condition-fields, .spectral-editor-surface'))
      if (section === editorSection) focus()
      else window.requestAnimationFrame(focus)
      onToast(section === 'lines' ? '请先修正谱线中的无效数值' : '请先修正方法中的无效数值')
      return null
    }
    const line = lineEditor.current?.pendingEdit
    if (lineDirty && !line) {
      onToast('谱线尚未就绪，请稍后重试')
      return null
    }
    // 只改谱线时不回写方法条件。改其他条件时保留历史平均谱的帧范围。
    return {
      expected_latest_version: selected.latest_version ?? undefined,
      conditions: edited ? conditions : undefined,
      line_edit: line ?? undefined
    }
  }

  const showSaveError = (error: unknown) => {
    const validation = methodValidationIssues(error)
    const issue = validation[0]
    const index = issue ? lineIssueIndex(issue.field) : undefined
    if (issue && lineEditor.current?.showValidation(issue)) {
      chooseSection('lines')
      return
    }
    if (issue && index === undefined) chooseSection('conditions')
    const line = index === undefined ? undefined : selectedVersion?.lines[index]
    const imported = selectedVersion?.legacy_imported === true || conditions?.storage_profile === 'legacy_specdirect_202'
    const message = line && index !== undefined
      ? `${line.element} ${line.wavelength_nm.toFixed(4)} nm · ${describeLineIssue(issue, index, line, imported).message}`
      : error instanceof Error ? error.message : '方法保存失败'
    setSaveError({ message, issues: validation })
  }

  const currentLayout = options?.ccd_layouts.find(
    (item) => item.id === Number(conditions?.ccd_layout_id) || item.name === String(conditions?.ccd_layout_id)
  )
  const currentCalibration = options?.dispersion_calibrations.find(
    (item) =>
      item.id === Number(conditions?.dispersion_calibration_id) ||
      item.name === String(conditions?.dispersion_calibration_id)
  )

  const changeCalibration = (calibrationId: number) => {
    const calibration = options?.dispersion_calibrations.find((item) => item.id === calibrationId && item.enabled)
    const layout = options?.ccd_layouts.find((item) => item.id === calibration?.ccd_layout_id)
    if (!calibration || !layout) return
    setAllowAutoRequests(true)
    // 只在用户选择色散曲线时带入 CCD；读取和保存其他参数保留既有配置。
    setConditions((previous) =>
      previous
        ? {
          ...previous,
          ccd_layout_id: layout.id,
          selected_ccds: [...layout.ccd_indices],
          dispersion_calibration_id: calibration.id
        }
        : previous
    )
  }

  function beginComposer(mode: 'create' | 'copy') {
    if (mode === 'copy' && !selected) return onToast('请先选择要另存的方法')
    setComposer(mode)
    setComposerName(mode === 'copy' ? selected?.name + '-副本' : '')
  }

  function cancelComposer() {
    setComposer(null)
    setComposerName('')
    setSaveError(null)
  }

  function clearErrors() {
    setSaveError(null)
    lineEditor.current?.clearError()
  }

  return {
    conditions, baseline, conditionProblem, draftMethodId, currentCalibration, currentLayout,
    storedIssues, issues, hasIssue, saveError, showSaveError, clearErrors,
    editor, lineEditor, lineEditorRevision, invalidLine, invalidConditions, trackInvalidNumbers,
    lineDirty, setLineDirty, localEdits, unsaved, formDirty, readDirtyGuard, clearLocalEdits,
    composer, composerName, setComposerName, beginComposer, cancelComposer,
    setCondition, changeCalibration, collectEdits
  }
}
