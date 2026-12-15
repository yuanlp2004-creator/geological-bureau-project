import { runPageAction } from '../../layout/runPageAction'
import { convertLineUnit } from '../../components/analysisUnits'
import { useConfirmation } from '../../components/ActionConfirmation'
import { AlertTriangle, X } from 'lucide-react'
import { useCallback, useEffect, useId, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState, type Ref } from 'react'
import {
  api,
  type LineDetectability,
  type MethodConditions,
  type MethodLineCollection,
  type MethodOptions,
  type MethodValidationIssue,
  type SpectralLine,
  type SpectralLineInput,
  type SpectralLineOptions
} from '../../api'
import type { MethodLineEdit } from '../../api/methods'
import { reportInvalidNumericInput } from '../../components/NumericInput'
import { SpectralLineEditor } from './SpectralLineEditor'
import { SpectralLineList } from './SpectralLineList'
import { defaultLine, lineToInput, methodExposureMode } from './spectralLineDraft'
import { defaultSpectralLineFilters, filterSpectralLines, locateSpectralLine } from './spectralLineFilters'
import { availableId } from '../../stores/workbenchRestore'
import { lineFormIsDirty } from '../../layout/navigationGuard'
import { describeLineIssue, lineIssueFields, lineIssueIndex, methodValidationIssues } from './methodValidation'

type LineValidationNotice = ReturnType<typeof describeLineIssue> & { draft: SpectralLineInput }

export type LineEditorHandle = {
  pendingEdit: MethodLineEdit | null
  showValidation: (issue: MethodValidationIssue) => boolean
  clearError: () => void
}

export function SpectralLinesPanel({
  editorRef,
  visible,
  copying,
  onBusyChange,
  methodId,
  conditions,
  importedStandards,
  methodOptions,
  initialLineId,
  onSelectedLineChange,
  onDirtyChange,
  token,
  canWrite,
  onChanged,
  onToast
}: {
  editorRef: Ref<LineEditorHandle>
  visible: boolean
  copying: boolean
  onBusyChange: (busy: boolean) => void
  methodId: number
  conditions: MethodConditions | null
  importedStandards: boolean
  methodOptions: MethodOptions | null
  initialLineId?: string | null
  onSelectedLineChange?: (lineId: string | null) => void
  onDirtyChange?: (dirty: boolean) => void
  token: string
  canWrite: boolean
  onChanged: () => Promise<void>
  onToast: (message: string) => void
}) {
  const confirm = useConfirmation()
  const [listCollapsed, setListCollapsed] = useState(false)
  const [collection, setCollection] = useState<MethodLineCollection | null>(null)
  const [options, setOptions] = useState<SpectralLineOptions | null>(null)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [draft, setDraft] = useState<SpectralLineInput>(defaultLine)
  const [creating, setCreating] = useState(false)
  const [detectability, setDetectability] = useState<LineDetectability | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | LineValidationNotice | null>(null)
  const [filters, setFilters] = useState(defaultSpectralLineFilters)
  const [batchSelectedIds, setBatchSelectedIds] = useState<ReadonlySet<string>>(() => new Set())
  const [location, setLocation] = useState<{ id: string; focus: boolean } | null>(null)

  const workbench = useRef<HTMLDivElement>(null)
  const errorId = useId()
  const linesRequest = useRef(0)
  const initialSelection = useRef(initialLineId)
  const lineSelection = useRef<string | null>(null)
  const lastLines = useRef<MethodLineCollection | null>(null)
  const currentMethod = useRef({ methodId, token })
  currentMethod.current = { methodId, token }
  useLayoutEffect(() => {
    lineSelection.current = selectedId
  }, [selectedId])
  useLayoutEffect(() => () => { linesRequest.current++ }, [methodId, token])
  const loadLines = useCallback((preserveEditor = false, compareWith?: MethodLineCollection) => {
    if (currentMethod.current.methodId !== methodId || currentMethod.current.token !== token) return Promise.resolve()
    const requestId = ++linesRequest.current
    const isCurrent = () =>
      requestId === linesRequest.current &&
      currentMethod.current.methodId === methodId &&
      currentMethod.current.token === token
    return runPageAction(setError, '无法读取谱线',
      () => Promise.all([
        api.methodLines(token, methodId),
        api.spectralLineOptions(token)
      ]),
      ([nextCollection, nextOptions]) => {
        const nextId = availableId(nextCollection.lines.map(line => line.id), initialSelection.current ?? lineSelection.current)
        const nextLine = nextCollection.lines.find(line => line.id === nextId)
        const unchanged = compareWith?.version === nextCollection.version
          && compareWith.state === nextCollection.state
          && JSON.stringify(compareWith.lines.map(lineToInput)) === JSON.stringify(nextCollection.lines.map(lineToInput))
        initialSelection.current = undefined
        lastLines.current = nextCollection
        setCollection(nextCollection)
        setOptions(nextOptions)
        setError(null)
        if ((preserveEditor || unchanged) && (!lineSelection.current || nextLine?.id === lineSelection.current)) return
        setCreating(false)
        setSelectedId(nextId ?? null)
        setDraft(nextLine ? lineToInput(nextLine) : defaultLine())
        setDetectability(nextLine?.detectability ?? null)
      }, { isCurrent })
  }, [methodId, token])

  useEffect(() => {
    const previous = lastLines.current?.method_id === methodId ? lastLines.current : undefined
    if (!previous) setCollection(null)
    void loadLines(false, previous)
  }, [loadLines, methodId])
  useEffect(() => {
    setCreating(false)
    setSelectedId(null)
    setFilters(defaultSpectralLineFilters)
    setBatchSelectedIds(new Set())
    setLocation(null)
  }, [methodId])
  useEffect(() => {
    setBusy(false)
    saving.current = null
  }, [methodId, token])

  useEffect(() => {
    if (!collection) return
    const lineIds = new Set(collection.lines.map(line => line.id))
    setBatchSelectedIds(previous => {
      const available = new Set([...previous].filter(id => lineIds.has(id)))
      return available.size === previous.size ? previous : available
    })
  }, [collection])

  const selected = collection?.lines.find((line) => line.id === selectedId) ?? null
  const visibleLines = useMemo(() => filterSpectralLines(collection?.lines ?? [], filters), [collection, filters])
  const ccdLayout = methodOptions?.ccd_layouts.find(layout =>
    String(layout.id) === String(conditions?.ccd_layout_id) || layout.name === conditions?.ccd_layout_id)
  const savedInput = useMemo(() => selected ? lineToInput(selected) : null, [selected])
  const dirty = creating || lineFormIsDirty(draft, savedInput)
  const lineIndex = creating ? collection?.lines.length ?? 0 : collection?.lines.findIndex(line => line.id === selectedId) ?? -1
  // 背景内标自动引用唯一参考基线。顶部保存、另存为和单独保存谱线使用相同输入。
  const input = draft.internal_standard_mode === 'background' && !draft.background_line_id
    ? { ...draft, background_line_id: collection?.lines.find((line) => line.line_type === 'baseline' && line.enabled)?.id ?? null }
    : draft
  const showValidation = (issue: MethodValidationIssue) => {
    if (lineIndex < 0 || !lineIssueFields(issue, lineIndex).length) return false
    setError({ ...describeLineIssue(issue, lineIndex, draft, importedStandards), draft })
    return true
  }
  useImperativeHandle(editorRef, () => ({
    pendingEdit: dirty ? { line_id: creating ? null : selectedId, input } : null,
    showValidation,
    clearError: () => setError(null),
  }))
  const validation = error && typeof error !== 'string' ? error : null
  const validationIsCurrent = validation !== null && !lineFormIsDirty(draft, validation.draft)
  const message = typeof error === 'string' ? error : validationIsCurrent ? validation.message : null
  const invalidFields = validationIsCurrent ? validation.fields : []
  useEffect(() => {
    if (validation && !validationIsCurrent) setError(null)
  }, [validation, validationIsCurrent])
  useLayoutEffect(() => {
    if (collection) onSelectedLineChange?.(selected?.id ?? null)
  }, [collection, selected?.id, onSelectedLineChange])
  useLayoutEffect(() => {
    onDirtyChange?.(dirty)
    return () => onDirtyChange?.(false)
  }, [dirty, onDirtyChange])
  useLayoutEffect(() => {
    onBusyChange(busy)
    return () => onBusyChange(false)
  }, [busy, onBusyChange])

  useEffect(() => {
    if (!creating && (!savedInput || (
      savedInput.wavelength_nm === draft.wavelength_nm &&
      savedInput.actual_wavelength_nm === draft.actual_wavelength_nm &&
      savedInput.scan_width_points === draft.scan_width_points
    ))) {
      setDetectability(selected?.detectability ?? null)
      return
    }
    setDetectability(null)
    if (!Number.isFinite(draft.wavelength_nm)) return
    let active = true
    const timer = window.setTimeout(() => {
      void api
        .detectLine(token, methodId, {
          line_id: creating ? undefined : selected?.id,
          new_line_angle_deg: creating ? draft.new_line_angle_deg : undefined,
          wavelength_nm: draft.wavelength_nm,
          actual_wavelength_nm: draft.actual_wavelength_nm,
          scan_width_points: draft.scan_width_points
        })
        .then((result) => {
          if (active) setDetectability(result)
        })
        .catch(() => {
          if (active) setDetectability(null)
        })
    }, 220)
    return () => {
      active = false
      window.clearTimeout(timer)
    }
  }, [creating, savedInput, selected, draft.actual_wavelength_nm, draft.scan_width_points, draft.wavelength_nm, draft.new_line_angle_deg, methodId, token])

  const updateDraft = <K extends keyof SpectralLineInput>(key: K, value: SpectralLineInput[K]) =>
    setDraft((previous) => ({ ...previous, [key]: value }))
  const hasUnsavedInput = () => dirty || Boolean(workbench.current?.querySelector(
    '.spectral-editor-surface [data-numeric-input]:invalid:not(:disabled)'
  ))
  const confirmDiscard = () => confirm({
    title: '放弃未保存的修改', message: '谱线有未保存的修改，确定放弃并继续？',
    confirmLabel: '放弃修改', cancelLabel: '继续编辑',
  })
  const edit = async (line: SpectralLine) => {
    if (line.id === selectedId && !creating) return
    if (busy || (hasUnsavedInput() && !await confirmDiscard())) return
    setError(null)
    setCreating(false)
    setSelectedId(line.id)
    setDraft(lineToInput(line))
    setDetectability(line.detectability ?? null)
  }
  const revealLine = (id: string, focus: boolean) => {
    const target = locateSpectralLine(collection?.lines ?? [], id, filters)
    if (!target) return
    setFilters(target.filters)
    setLocation({ id, focus })
    return target.line
  }
  const locateInList = (id: string) => {
    const line = revealLine(id, true)
    if (!line) return
    setListCollapsed(false)
    // 输入框里的无效原文也属于草稿，即使尚未写入 draft。
    if (!busy && !hasUnsavedInput()) void edit(line)
  }
  const toggleBatchSelection = (id: string) => setBatchSelectedIds(previous => {
    const next = new Set(previous)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    return next
  })
  const beginCreate = async () => {
    if (busy || !collection || creating || (hasUnsavedInput() && !await confirmDiscard())) return
    const next = convertLineUnit(defaultLine(), collection?.lines.find((line) => line.line_type === 'baseline')?.unit ?? 'ug/g')
    setCreating(true)
    setError(null)
    setSelectedId(null)
    setDraft(next)
    setDetectability(null)
  }

  const mutate = async (action: () => Promise<unknown>, success: string, preserveEditor = false) => {
    return runPageAction(setError, '谱线操作失败', async () => {
      await action()
      await Promise.all([loadLines(preserveEditor), onChanged()])
      onToast(success)
      setError(null)
    }, undefined, { setBusy })
  }

  const saving = useRef<object | null>(null)
  const save = async () => {
    if (saving.current || !canWrite || copying || selected?.line_type === 'baseline') return
    if (!reportInvalidNumericInput(workbench.current?.querySelector('.spectral-editor-surface')))
      return onToast('请先修正谱线中的无效数值')
    const creatingNow = creating
    const requestEpoch = linesRequest.current
    const valid = () =>
      currentMethod.current.methodId === methodId &&
      currentMethod.current.token === token &&
      requestEpoch === linesRequest.current
    const submission = {}
    saving.current = submission
    setBusy(true)
    setError(null)
    try {
      const result = creatingNow
        ? await api.createLine(token, methodId, input)
        : selectedId
          ? await api.updateLine(token, methodId, selectedId, input)
          : null
      if (!result) throw new Error('请选择谱线')
      if (!valid()) return
      const revision = result.version
      if (!revision) throw new Error('保存已完成，请刷新读取方法版本后继续编辑')
      const changedId = result.changed_line_id ?? selectedId
      const previousDetection = new Map(collection?.lines.map(line => [line.id, line.detectability]))
      const next = { method_id: methodId, version: revision.version, state: revision.state,
        lines: revision.lines.map(line => ({ ...line, detectability: line.detectability ?? (
          line.id === changedId ? detectability ?? undefined : previousDetection.get(line.id)
        ) })),
        exposure_mode: methodExposureMode(revision.conditions, revision.lines), frame_count: revision.conditions.frame_count }
      setCollection(next)
      lastLines.current = next
      const saved = next.lines.find(line => line.id === changedId)
      if (saved) {
        setSelectedId(saved.id)
        setDraft(lineToInput(saved))
      }
      setCreating(false)
      setError(null)
      onToast(creatingNow ? '谱线已添加，请保存方法使修改生效' : '谱线已更新，请保存方法使修改生效')
      await onChanged()
    } catch (cause) {
      if (!valid()) return
      const lines = collection?.lines ?? []
      const issues = methodValidationIssues(cause)
      const issue = issues.find(item => lineIssueFields(item, lineIndex).length > 0) ?? issues[0]
      if (!issue) {
        setError(cause instanceof Error ? cause.message : '谱线保存失败')
      } else if (!showValidation(issue)) {
        const index = lineIssueIndex(issue.field)
        const line = index === undefined ? undefined : lines[index]
        setError(line && index !== undefined
          ? `${line.element} ${line.wavelength_nm.toFixed(4)} nm · ${describeLineIssue(issue, index, line, importedStandards).message}`
          : issue.message)
      }
    } finally {
      if (saving.current === submission) saving.current = null
      if (valid()) setBusy(false)
    }
  }

  const toggle = async (line: SpectralLine) => {
    if (hasUnsavedInput() && !await confirmDiscard()) return
    const input = lineToInput(line)
    input.enabled = !input.enabled
    void mutate(() => api.updateLine(token, methodId, line.id, input), input.enabled ? '谱线已启用' : '谱线已停用')
  }

  const remove = async (line: SpectralLine) => {
    if (!(await confirm({
      title: '删除谱线',
      message: `确认删除 ${line.element} ${line.wavelength_nm.toFixed(4)} nm？${hasUnsavedInput() ? '该谱线未保存的修改将一并放弃。' : ''}`,
      confirmLabel: '删除',
    }))) return
    void mutate(() => api.deleteLine(token, methodId, line.id), '谱线已删除')
  }

  const reorder = (ordered: SpectralLine[], success: string) => {
    if (selectedId) revealLine(selectedId, false)
    void mutate(
      () =>
        api.reorderLines(
          token,
          methodId,
          ordered.map((line) => line.id)
        ),
      success,
      true
    )
  }

  const movable = collection?.lines.filter((line) => line.line_type !== 'baseline') ?? []
  const sortBy = (key: 'element' | 'wavelength_nm') =>
    reorder(
      [...movable].sort((left, right) =>
        key === 'element'
          ? left.element.localeCompare(right.element) || left.wavelength_nm - right.wavelength_nm
          : left.wavelength_nm - right.wavelength_nm
      ),
      key === 'element' ? '已按元素排序' : '已按波长排序'
    )
  const move = (line: SpectralLine, offset: number) => {
    const index = movable.findIndex((item) => item.id === line.id)
    const target = index + offset
    if (index < 0 || target < 0 || target >= movable.length) return
    const ordered = [...movable]
      ;[ordered[index], ordered[target]] = [ordered[target], ordered[index]]
    reorder(ordered, '谱线顺序已更新')
  }

  const setLineType = (lineType: SpectralLineInput['line_type']) =>
    setDraft((previous) => ({
      ...previous,
      line_type: lineType,
      standard_points:
        lineType === 'analysis'
          ? previous.standard_points.length >= 4
            ? previous.standard_points
            : defaultLine().standard_points
          : [],
      internal_standard_mode: lineType === 'analysis' ? previous.internal_standard_mode : 'none',
      internal_standard_line_id: lineType === 'analysis' ? previous.internal_standard_line_id : null
    }))

  const backgroundLines = collection?.lines.filter((line) => line.line_type === 'baseline' && line.enabled) ?? []
  const alignmentLines =
    collection?.lines.filter(
      (line) => ['positioning', 'internal_standard'].includes(line.line_type) && line.enabled && line.id !== selectedId
    ) ?? []
  const internalLines =
    collection?.lines.filter(
      (line) => line.line_type === 'internal_standard' && line.enabled && line.id !== selectedId
    ) ?? []
  const isBaseline = !creating && selected?.line_type === 'baseline'

  return (
    <div ref={workbench} style={visible ? undefined : { display: 'none' }}
      className={`spectral-workbench ${listCollapsed ? 'list-collapsed' : ''}`} data-testid="spectral-lines-panel">
      {message && (
        <div className="auth-error spectral-error">
          <div className="spectral-error-message">
            <AlertTriangle size={15} aria-hidden="true" />
            <span id={errorId} role="alert">{message}</span>
          </div>
          <button type="button" className="spectral-error-dismiss" aria-label="关闭谱线提示" title="关闭谱线提示"
            onClick={() => setError(null)}>
            <X size={12} aria-hidden="true" />
          </button>
        </div>
      )}
      <SpectralLineList
        listCollapsed={listCollapsed}
        collection={collection}
        canWrite={canWrite}
        beginCreate={beginCreate}
        busy={busy || copying}
        sortBy={sortBy}
        movable={movable}
        selectedId={selectedId}
        creating={creating}
        edit={edit}
        visibleLines={visibleLines}
        filters={filters}
        setFilters={setFilters}
        ccdLayout={ccdLayout}
        batchSelectedIds={batchSelectedIds}
        toggleBatchSelection={toggleBatchSelection}
        clearBatchSelection={() => setBatchSelectedIds(new Set())}
        location={location}
        onLocate={locateInList}
      />

      <SpectralLineEditor
        manualAngles={conditions?.angle_exposures.every(angle => Array.isArray(angle.line_ids))
          ? conditions.angle_exposures.map(angle => angle.angle_deg) : []}
        key={creating ? 'new' : selectedId}
        copying={copying}
        invalidFields={invalidFields}
        errorId={errorId}
        singleFrameExposure={conditions?.storage_profile === 'legacy_specdirect_202'}
        importedStandards={importedStandards}
        exposureEnabled={(conditions?.exposure_mode ?? collection?.exposure_mode) === 'line_interval'}
        frameCount={conditions?.frame_count ?? collection?.frame_count ?? 20}
        listCollapsed={listCollapsed}
        setListCollapsed={setListCollapsed}
        creating={creating}
        selected={selected}
        isBaseline={isBaseline}
        canWrite={canWrite && !busy}
        move={move}
        busy={busy}
        movable={movable}
        toggle={toggle}
        remove={remove}
        draft={draft}
        setLineType={setLineType}
        updateDraft={updateDraft}
        options={options}
        setDraft={setDraft}
        detectability={detectability}
        backgroundLines={backgroundLines}
        alignmentLines={alignmentLines}
        internalLines={internalLines}
        save={save}
      />
    </div>
  )
}
