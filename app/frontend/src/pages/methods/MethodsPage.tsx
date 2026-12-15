import { OpenLegacyFile } from '../../components/OpenLegacyFile'
import { PageHeading } from '../../components/PageHeading'
import { useConfirmation } from '../../components/ActionConfirmation'
import { roundHalfEven } from '../../components/legacyObservation'
import {
  AlertTriangle,
  Check,
  PlayCircle,
  Plus,
  Printer,
  RefreshCw,
  Save,
  SlidersHorizontal,
  Trash2,
  X
} from 'lucide-react'
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import {
  api,
  type AuthUser,
  type CurrentMethodState,
  type MethodConditions,
  type MethodValidationIssue,
  type MethodOptions,
  type MethodRecord
} from '../../api'
import type { MethodEdits } from '../../api/methods'
import { reportInvalidNumericInput } from '../../components/NumericInput'
import { MethodExcitation } from './MethodExcitation'
import { MethodAngles } from './MethodAngles'
import { methodExposureMode } from './spectralLineDraft'
import { MethodGeometry } from './MethodGeometry'
import { MethodPrintPanel } from './MethodPrintPanel'
import { MethodQuality } from './MethodQuality'
import { SpectralLinesPanel, type LineEditorHandle } from './SpectralLinesPanel'
import { describeLineIssue, lineIssueIndex, methodValidationIssues } from './methodValidation'
import type { MethodShortcutRequest } from './methodShortcuts'
import { OpenMethodDialog, openPublishedMethod } from './OpenMethodDialog'
import { useWorkbenchVisit, type MethodsPageSnapshot, type WorkbenchIdentity } from '../../stores/workbenchStore'
import { methodEditorSection, restoreMethodsSelection } from '../../stores/workbenchRestore'
import { methodFormIsDirty, type DirtyGuard, type GuardNavigation, type RegisterDirtyGuard } from '../../layout/navigationGuard'

const viewForSection = (section: MethodsPageSnapshot['editorSection']) => section === 'print' ? 'print-preview' : section
const unsavedLineReason = '谱线有未保存的修改，确定放弃并继续？'
const invalidNumber = '[data-numeric-input]:invalid:not(:disabled):not([data-observation-input])'

export function MethodsPage({
  token,
  userId,
  permissionsKey,
  methodVersionId,
  currentUser,
  currentMethod,
  initialSection,
  explicitInitialSection,
  navigationId,
  shortcut,
  onShortcutHandled,
  onViewChange,
  onCurrentMethodChange,
  switchBlockedReason,
  registerDirtyGuard,
  guardNavigation,
  onToast
}: WorkbenchIdentity & {
  token: string
  currentUser: AuthUser
  currentMethod: CurrentMethodState | null
  initialSection: string | null
  explicitInitialSection: boolean
  navigationId: number
  shortcut?: MethodShortcutRequest | null
  onShortcutHandled?: () => void
  onViewChange: (view: string) => void
  onCurrentMethodChange: (method: CurrentMethodState) => void
  switchBlockedReason?: () => string | null
  registerDirtyGuard: RegisterDirtyGuard
  guardNavigation: GuardNavigation
  onToast: (message: string) => void
}) {
  const confirm = useConfirmation()
  const [methods, setMethods] = useState<MethodRecord[]>([])
  const [options, setOptions] = useState<MethodOptions | null>(null)
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const [conditions, setConditions] = useState<MethodConditions | null>(null)
  const [draftMethodId, setDraftMethodId] = useState<number | null>(null)
  const [composer, setComposer] = useState<'create' | 'copy' | null>(null)
  const [composerName, setComposerName] = useState('')
  const [editorSection, setEditorSection] = useState<MethodsPageSnapshot['editorSection']>('conditions')
  const [selectedLineId, setSelectedLineId] = useState<string | null>(null)
  const [lineDirty, setLineDirty] = useState(false)
  const [invalidConditions, setInvalidConditions] = useState(false)
  const [invalidLine, setInvalidLine] = useState(false)
  const editor = useRef<HTMLElement>(null)
  const lineEditor = useRef<LineEditorHandle>(null)
  const [lineEditorRevision, setLineEditorRevision] = useState(0)
  const [allowAutoRequests, setAllowAutoRequests] = useState(true)
  const [methodBusy, setBusy] = useState(false)
  const [lineBusy, setLineBusy] = useState(false)
  const busy = methodBusy || lineBusy
  const [loadError, setLoadError] = useState<string | null>(null)
  const [saveError, setSaveError] = useState<{ message: string; issues: MethodValidationIssue[] } | null>(null)
  const actionPending = useRef(false)
  const canWrite = currentUser.permissions.includes('methods.write')
  const methodPicker = useRef<HTMLSelectElement>(null)
  const handledShortcut = useRef<number | null>(null)
  const [openingMethod, setOpeningMethod] = useState(false)
  const [openError, setOpenError] = useState<string | null>(null)

  const visit = useWorkbenchVisit('methods', { userId, permissionsKey, methodVersionId }, token)
  const [loadedVisit, setLoadedVisit] = useState<typeof visit | null>(null)
  const loaded = useRef<typeof visit | null>(null)
  const selection = useRef<MethodsPageSnapshot>({ selectedMethodId: null, editorSection: 'conditions', selectedLineId: null })
  const externalSection = useRef<MethodsPageSnapshot['editorSection'] | undefined>(undefined)
  const openedMethodId = useRef<number | null>(null)
  const savedSelection = useRef<MethodsPageSnapshot | null>(null)
  const reportView = useRef(onViewChange)
  useLayoutEffect(() => { reportView.current = onViewChange }, [onViewChange])
  useLayoutEffect(() => {
    selection.current = { selectedMethodId: selectedId, editorSection, selectedLineId }
    if (loadedVisit === visit) visit.save(selection.current)
  }, [visit, loadedVisit, selectedId, editorSection, selectedLineId])
  useLayoutEffect(() => {
    externalSection.current = explicitInitialSection ? methodEditorSection(initialSection) : undefined
    if (loaded.current !== visit || externalSection.current === undefined) return
    setAllowAutoRequests(true)
    setEditorSection(externalSection.current)
  }, [visit, initialSection, explicitInitialSection, navigationId])

  const load = useCallback(async (opened?: CurrentMethodState, preferredId?: number) => {
    const request = visit.beginLoad()
    if (!request.valid()) return false
    try {
      const [nextMethods, nextOptions, nextCurrent] = await Promise.all([
        api.methods(token),
        api.methodOptions(token),
        opened ?? api.currentMethod(token)
      ])
      if (!request.valid()) return false
      if (opened) openedMethodId.current = opened.method_id
      onCurrentMethodChange(nextCurrent)
      if ((nextCurrent.referenced_version?.id ?? null) !== methodVersionId) return true

      const firstLoad = loaded.current !== visit
      const snapshot = request.consume()
      const desiredMethodId = preferredId ?? openedMethodId.current
      const previous = selection.current
      const intent = savedSelection.current ?? (firstLoad ? snapshot : previous)
      const next = restoreMethodsSelection(nextMethods, nextCurrent.method_id,
        desiredMethodId == null ? intent : { ...intent, selectedMethodId: desiredMethodId,
          selectedLineId: intent?.selectedMethodId === desiredMethodId ? intent.selectedLineId : null,
          editorSection: intent?.editorSection ?? 'conditions' },
        firstLoad && !savedSelection.current ? externalSection.current : undefined)
      savedSelection.current = null
      openedMethodId.current = null
      if (firstLoad) setAllowAutoRequests(snapshot === null)
      setMethods(nextMethods.filter(method => method.status !== 'deleted'))
      setOptions(nextOptions)
      setSelectedId(next.selectedMethodId)
      setEditorSection(next.editorSection)
      setSelectedLineId(next.selectedLineId)
      loaded.current = visit
      setLoadedVisit(visit)
      setLoadError(null)
      if (firstLoad && snapshot) reportView.current(viewForSection(next.editorSection))
      return true
    } catch (error) {
      if (!request.valid()) return false
      savedSelection.current = null
      setLoadError(error instanceof Error ? error.message : '无法读取方法数据')
      return false
    }
  }, [methodVersionId, onCurrentMethodChange, token, visit])

  useEffect(() => {
    void load()
  }, [load])
  const selected = methods.find((item) => item.id === selectedId) ?? null
  const selectedVersion = selected?.version ?? null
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
  const trackInvalidNumbers = () => {
    setInvalidConditions(Boolean(editor.current?.querySelector(`.method-condition-fields ${invalidNumber}`)))
    setInvalidLine(Boolean(editor.current?.querySelector(`.spectral-editor-surface ${invalidNumber}`)))
  }
  useLayoutEffect(() => { setInvalidLine(false) }, [selectedLineId])

  const resetDraft = useCallback(() => {
    if (!selected?.version) return
    setConditions(baseline ? structuredClone(baseline) : null)
    setDraftMethodId(selected.id)
  }, [selected, baseline])
  // 旧方法的曝光模式可由逐线区间推断。只保存谱线时，不能用推断结果重置其他条件。
  const draftBaseline = JSON.stringify([selected?.id, selectedVersion?.conditions])
  const previousDraftBaseline = useRef<{ key: string; mode: MethodConditions['exposure_mode'] } | null>(null)
  useLayoutEffect(() => {
    const previous = previousDraftBaseline.current
    previousDraftBaseline.current = { key: draftBaseline, mode: baseline?.exposure_mode }
    if (previous?.key !== draftBaseline) resetDraft()
    else if (baseline && previous.mode !== baseline.exposure_mode) {
      setConditions(draft => draft && draft.exposure_mode === previous.mode
        ? { ...draft, exposure_mode: baseline.exposure_mode } : draft)
    }
  }, [draftBaseline, baseline, resetDraft])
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
  const refresh = () => void guardNavigation(readDirtyGuard, async () => {
    if (actionPending.current) return
    actionPending.current = true
    setBusy(true)
    try {
      if (await load()) {
        resetDraft()
        clearLocalEdits()
      }
    } finally {
      actionPending.current = false
      setBusy(false)
    }
  })

  const chooseMethod = (id: number) => {
    if (id === selectedId) return
    void guardNavigation(readDirtyGuard, () => {
      const next = restoreMethodsSelection(methods, id, null)
      setAllowAutoRequests(true)
      setSelectedId(next.selectedMethodId)
      setSelectedLineId(next.selectedLineId)
      clearLocalEdits()
    })
  }
  const chooseSection = (section: MethodsPageSnapshot['editorSection']) => {
    if (section === editorSection) return
    void guardNavigation(() => null, () => {
      setAllowAutoRequests(true)
      setEditorSection(section)
      onViewChange(viewForSection(section))
    })
  }

  useEffect(() => {
    if (!shortcut || handledShortcut.current === shortcut.id || (loadedVisit !== visit && !loadError)) return
    if (selected?.version && draftMethodId !== selected.id) return
    handledShortcut.current = shortcut.id
    onShortcutHandled?.()
    if (busy) return onToast('方法操作进行中，请稍后再试')
    if (shortcut.action === 'open') {
      if (!canWrite) return
      if (composer) return onToast('请先完成或取消当前方法表单')
      setOpenError(null)
      setOpeningMethod(true)
      return
    }
    if (!canWrite) return
    const nextComposer = shortcut.action === 'copy' ? 'copy' : 'create'
    if (composer) {
      if (composer !== nextComposer) onToast('请先完成或取消当前方法表单')
      return
    }
    if (shortcut.action === 'copy') {
      if (!selected) return onToast('请先选择要另存的方法')
      setComposer('copy')
      setComposerName(`${selected.name}-副本`)
    } else {
      setComposer('create')
      setComposerName('')
    }
  }, [shortcut, visit, loadedVisit, loadError, busy, canWrite, selected, draftMethodId, composer, onShortcutHandled, onToast])

  useEffect(() => setSaveError(null), [selectedId, selectedVersion?.id, conditions])

  const setCondition = <K extends keyof MethodConditions>(key: K, value: MethodConditions[K]) => {
    setAllowAutoRequests(true)
    // 数字框失焦也会提交当前值。仅在真正改动时联动实际基线、空白次数和存储范围。
    setConditions((previous) => (previous && previous[key] !== value ? { ...previous, [key]: value,
      ...(key === 'sampling_period_seconds'
        ? { dark_frame_count: roundHalfEven((options?.dark_round_time_seconds ?? 8) / Number(value)) } : {}),
      ...(key === 'frame_count' ? { angle_exposures: previous.angle_exposures.map((angle) =>
        ({ ...angle, start_frame: 1, end_frame: value as number })) } : {}),
      ...(key === 'reference_wavelength_nm' ? { actual_reference_wavelength_nm: value as number } : {}) } : previous))
  }
  const openSelectedMethod = async (id: number) => {
    if (!canWrite || actionPending.current || busy) return
    const reportError = openingMethod ? setOpenError : onToast
    const blocked = switchBlockedReason?.()
    if (blocked) { reportError(blocked); return }
    if (!await guardNavigation(readDirtyGuard, () => {
      actionPending.current = true
      setBusy(true)
    })) return
    setOpenError(null)
    try {
      const currentBlock = switchBlockedReason?.()
      if (currentBlock) { reportError(currentBlock); return }
      const opened = await openPublishedMethod(token, id)
      resetDraft()
      clearLocalEdits()
      openedMethodId.current = opened.method_id
      onCurrentMethodChange(opened)
      const refreshed = (opened.referenced_version?.id ?? null) !== methodVersionId || await load(opened)
      setOpeningMethod(false)
      onToast(refreshed ? '当前方法已打开' : '方法已打开，状态刷新失败，请刷新页面')
    } catch (error) {
      reportError(error instanceof Error ? error.message : '打开方法失败，请重试')
    } finally {
      actionPending.current = false
      setBusy(false)
    }
  }
  const hasIssue = (field: string) =>
    issues.some(
      (issue) => issue.field === field || issue.field.startsWith(`${field}.`) || issue.field.startsWith(`${field}[`)
    )
  const notifyError = (error: unknown, fallback: string) => onToast(error instanceof Error ? error.message : fallback)

  const runAction = async (action: () => Promise<string>, onError = (error: unknown) => notifyError(error, '方法操作失败')) => {
    if (actionPending.current || busy) return
    actionPending.current = true
    setBusy(true)
    try {
      const success = await action()
      onToast(await load() ? success : `${success}，列表刷新失败，请重新读取`)
    } catch (error) {
      onError(error)
    } finally {
      actionPending.current = false
      setBusy(false)
    }
  }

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
    // 不回写未改动的兼容字段。实际编辑方法条件才将采集存储范围统一为全帧。
    return {
      expected_latest_version: selected.latest_version ?? undefined,
      conditions: edited ? { ...conditions, angle_exposures: conditions.angle_exposures.map(angle =>
        ({ ...angle, start_frame: 1, end_frame: conditions.frame_count })) } : undefined,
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

  const acceptMethod = (method: MethodRecord) => {
    clearLocalEdits()
    const lineId = method.changed_line_id ?? selectedLineId
    savedSelection.current = { selectedMethodId: method.id, editorSection, selectedLineId: lineId }
    setSelectedId(method.id)
    setSelectedLineId(lineId)
    // 写入回执已经给出完整方法。后续重读列表失败时也不能再用旧版本提交。
    setMethods(previous => previous.some(item => item.id === method.id)
      ? previous.map(item => item.id === method.id ? method : item)
      : [...previous, method])
  }

  const saveMethod = () => {
    if (!canWrite || !selected || busy || actionPending.current || composer) return
    const edits = collectEdits()
    if (!edits) return
    setSaveError(null)
    lineEditor.current?.clearError()
    void runAction(async () => {
      const saved = await api.saveMethod(token, selected.id, edits)
      if (saved.version?.id === selectedVersion?.id) return '方法已保存，无修改'
      acceptMethod(saved)
      return saved.is_current && saved.status === 'active' ? '方法已保存，当前方法已更新' : '方法已保存，可打开使用'
    }, showSaveError)
  }

  const submitComposer = async (event: FormEvent) => {
    event.preventDefault()
    if (!canWrite || !composer || !composerName.trim() || busy || actionPending.current) return
    const copying = composer === 'copy'
    const edits = copying ? collectEdits() : null
    if (copying && (!edits || !selected)) return
    if (!await guardNavigation(() => !copying && localEdits ? readDirtyGuard() : null, () => {
      actionPending.current = true
      setBusy(true)
    })) return
    try {
      setSaveError(null)
      if (copying) lineEditor.current?.clearError()
      const created = copying && selected && edits
        ? await api.copyMethod(token, selected.id, composerName, edits)
        : await api.createMethod(token, { name: composerName })
      acceptMethod(created)
      const refreshed = await load(undefined, created.id)
      onToast(!refreshed ? '方法已创建，列表刷新失败，请重新读取'
        : copying ? '方法副本已创建，请核对后保存' : '新方法已创建，请配置后保存')
    } catch (error) {
      if (copying) showSaveError(error)
      else notifyError(error, '创建方法失败')
    } finally {
      actionPending.current = false
      setBusy(false)
    }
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

  const workbench = (
    <div
      className="page-content methods-page refined-page"
      data-testid="methods-page"
      data-navigation-view={viewForSection(editorSection)}
    >
      {canWrite && openingMethod && <OpenMethodDialog token={token} methods={methods} selectedId={selectedId} busy={busy} error={openError}
        onOpen={id => void openSelectedMethod(id)} onCancel={() => setOpeningMethod(false)} onBusyChange={setBusy}
        onImported={async () => {
          const next = await api.methods(token)
          setMethods(current => [...current, ...next.filter(item => !current.some(existing => existing.id === item.id))])
          onToast('方法已加入列表，请选择要打开的已保存方法')
        }} />}
      <section className="surface method-action-bar method-context-bar">
        <div className="method-context-main">
          <div className="method-picker">
            
            <select
              ref={methodPicker}
              aria-label="选择编辑方法"
              title={selected?.name}
              value={selectedId ?? ''}
              onChange={(event) => chooseMethod(Number(event.target.value))}
              disabled={busy || methods.length === 0}
            >
              {methods.length === 0 && <option value="">暂无方法</option>}
              {methods.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name}
                  {item.is_current ? ' · 当前运行' : ''}
                  {item.status === 'paused' ? ' · 已停用' : ''}
                </option>
              ))}
            </select>
          </div>
          {selected && (
            <div className="method-context-status">
              <span className={`version-chip ${selectedVersion?.state}`}>
                {unsaved ? '待保存' : '已保存'}
              </span>
              {selected.is_current && <span className="current-chip">当前运行</span>}
              {selected.status !== 'active' && (
                  <span className="issue-chip">{selected.status === 'paused' ? '已停用' : '已删除'}</span>
              )}
              {issues.length > 0 && (
                <span className="issue-chip">
                  <AlertTriangle size={13} />
                  {issues.length} 项待修正
                </span>
              )}
            </div>
          )}
        </div>
        <div className="method-context-actions">
          <div className="method-actions">


            {canWrite && selected && (
              <>
                <button
                  className="primary-button"
                  onClick={saveMethod}
                  disabled={busy || Boolean(composer) || selected.status === 'deleted' || Boolean(conditionProblem) || !conditions}
                >
                  <Save size={15} />
                  保存
                </button>
                {selected.published_version && (!selected.is_current || selected.status === 'paused') && selected.status !== 'deleted' && (
                  <button
                    className="secondary-button"
                    onClick={() => void openSelectedMethod(selected.id)}
                    disabled={busy || Boolean(composer) || Boolean(conditionProblem)}
                    title={unsaved ? '使用已发布版本，尚未发布的草稿不会生效' : undefined}
                  >
                    <PlayCircle size={15} />
                    使用方法
                  </button>
                )}
                <button
                  className="icon-button danger"
                  title="删除方法"
                  onClick={async () => {
                    if (await confirm({
                      title: '删除方法',
                      message: `确认删除方法“${selected.name}”？历史版本仍会保留。${localEdits ? '未保存的修改将一并放弃。' : ''}`,
                      confirmLabel: '删除',
                    }))
                      void runAction(async () => {
                        await api.deleteMethod(token, selected.id)
                        clearLocalEdits()
                        return '方法已删除，历史版本已保留'
                      })
                  }}
                  disabled={busy || Boolean(composer)}
                >
                  <Trash2 size={15} />
                </button>
              </>
            )}
          </div>
          <div className="method-library-actions file-actions">
            <OpenLegacyFile onBusyChange={setBusy} token={token} purpose="methods" label="打开方法" disabled={busy} onOpened={async result => {
              if (unsaved || formDirty || lineDirty) {
                const next = await api.methods(token)
                setMethods(current => [...current, ...next.filter(item => !current.some(existing => existing.id === item.id))])
                onToast('方法已加入列表，当前未保存的编辑内容已保留')
              } else {
                await load(undefined, result.method_ids[0])
                onToast('方法库已打开，请从列表选择要使用的方法')
              }
            }}/>
            <button className="secondary-button" onClick={refresh} disabled={busy}>
              <RefreshCw size={16} />
              刷新
            </button>
            {canWrite && (
              <button
                className={selected ? 'secondary-button' : 'primary-button'}
                disabled={busy || Boolean(composer)}
                onClick={() => {
                  setComposer('create')
                  setComposerName('')
                }}
              >
                <Plus size={16} />
                新建方法
              </button>
            )}
          </div>
        </div>
      </section>
      {loadError && (
        <div className="auth-error">
          <AlertTriangle size={15} />
          {loadError}
        </div>
      )}
      {composer && (
        <form className="surface method-composer" onSubmit={submitComposer}>
          <div>
            <span className="section-kicker">{composer === 'copy' ? '另存为' : '新建方法'}</span>
            <strong>{composer === 'copy' ? `将“${selected?.name ?? ''}”另存为` : '创建新方法'}</strong>
          </div>
          <label className="field">
            <span>新方法名称</span>
            <input
              autoFocus
              disabled={busy}
              maxLength={20}
              value={composerName}
              onChange={(event) => setComposerName(event.target.value)}
              placeholder="GB18030 不超过 20 字节"
              required
            />
          </label>
          <button className="primary-button" disabled={busy}>
            <Check size={15} />
            确认
          </button>
          <button type="button" className="icon-button" title="取消" disabled={busy} onClick={() => {
            setComposer(null)
            setSaveError(null)
          }}>
            <X size={15} />
          </button>
        </form>
      )}
      <div className="method-workbench">
        <main className="method-editor" ref={editor} onChange={trackInvalidNumbers}
          onBlur={trackInvalidNumbers} onKeyDown={event => { if (event.key === 'Escape') trackInvalidNumbers() }}>
          {!selected || !conditions ? (
            conditionProblem ? <section className="surface method-issues" role="alert">
              <div><AlertTriangle size={17} /><strong>方法参数不完整</strong></div>
              <p>{conditionProblem}</p>
              <button className="secondary-button" disabled={busy} onClick={() => void load()}>重新读取方法</button>
            </section> : <section className="surface method-empty">
              <SlidersHorizontal size={30} />
              <h2>选择或新建方法</h2>
              <p>方法条件、版本状态和运行操作会显示在这里。</p>
            </section>
          ) : (
            <>
              {saveError && (
                <div className="auth-error" role="alert">
                  <AlertTriangle size={15} aria-hidden="true" />
                  <span>{saveError.message}</span>
                </div>
              )}
              {(editorSection === 'conditions' || invalidConditions) && (
                <div className="method-condition-fields" key={`${selected.id}:${lineEditorRevision}`}
                  style={{ display: editorSection === 'conditions' ? 'contents' : 'none' }}>
                  {storedIssues.length > 0 && !saveError && (
                    <section className="surface method-issues">
                      <div>
                        <AlertTriangle size={17} />
                        <strong>方法存在待修正项</strong>
                        <span>修正后点击保存；原有效版本保持不变。</span>
                      </div>
                      <ul>
                        {storedIssues.map((issue, index) => (
                          <li key={`${issue.field}-${index}`}>
                            <code>{issue.field}</code>
                            <span>{issue.message}</span>
                          </li>
                        ))}
                      </ul>
                    </section>
                  )}
                  <div className="method-parameters-grid">
                    <MethodGeometry
                      token={token}
                      autoReferenceOffset={allowAutoRequests}
                      hasIssue={hasIssue}
                      currentLayout={currentLayout}
                      changeCalibration={changeCalibration}
                      canWrite={canWrite && !busy}
                      options={options}
                      currentCalibration={currentCalibration}
                      setCondition={setCondition}
                      conditions={conditions}
                    />
                    <MethodExcitation
                      hasIssue={hasIssue}
                      conditions={conditions}
                      canWrite={canWrite && !busy}
                      setCondition={setCondition}
                    />
                  </div>
                  <MethodAngles
                    conditions={conditions}
                    original={baseline?.angle_exposures ?? []}
                    lines={selectedVersion?.lines ?? []}
                    layoutId={currentLayout?.id}
                    canWrite={canWrite && !busy}
                    hasIssue={hasIssue}
                    options={options}
                    onChange={(angles) => setCondition('angle_exposures', angles)}
                  />
                  <MethodQuality
                    hasIssue={hasIssue}
                    conditions={conditions}
                    canWrite={canWrite && !busy}
                    setCondition={setCondition}
                  />
                </div>
              )}
              {(editorSection === 'lines' || lineDirty || invalidLine || lineBusy) && (
                <SpectralLinesPanel
                  key={`lines:${selected.id}:${lineEditorRevision}`}
                  editorRef={lineEditor}
                  visible={editorSection === 'lines'}
                  copying={composer === 'copy'}
                  onBusyChange={setLineBusy}
                  methodId={selected.id}
                  conditions={conditions}
                  importedStandards={selectedVersion?.legacy_imported === true || conditions?.storage_profile === 'legacy_specdirect_202'}
                  methodOptions={options}
                  initialLineId={selectedLineId}
                  onSelectedLineChange={setSelectedLineId}
                  onDirtyChange={setLineDirty}
                  token={token}
                  canWrite={canWrite && !methodBusy}
                  onChanged={async () => { await load() }}
                  onToast={onToast}
                />
              )}
              {editorSection === 'print' && (
                <MethodPrintPanel
                  autoPreview={allowAutoRequests}
                  methodId={selected.id}
                  methodName={selected.name}
                  version={selectedVersion?.version ?? null}
                  token={token}
                  canWrite={canWrite && !busy}
                  onToast={onToast}
                />
              )}
            </>
          )}
        </main>
      </div>
    </div>
  )

  return (
    <>
      <PageHeading title="光谱方法" icon="conditions" navigation={selected && conditions && (
        <nav className="page-heading-switcher method-editor-tabs" aria-label="方法视图">
          <button type="button" aria-current={editorSection === 'conditions' ? 'page' : undefined}
            onClick={() => chooseSection('conditions')}>
            方法管理与参数
          </button>
          <button type="button" aria-current={editorSection === 'lines' ? 'page' : undefined}
            onClick={() => chooseSection('lines')}>
            分析谱线 <span className="method-line-count">{selectedVersion?.lines?.length ?? 1}</span>
          </button>
          <button type="button" aria-current={editorSection === 'print' ? 'page' : undefined}
            onClick={() => chooseSection('print')}>
            <Printer size={13} aria-hidden="true" />
            预览与打印
          </button>
        </nav>
      )} />
      {workbench}
    </>
  )
}
