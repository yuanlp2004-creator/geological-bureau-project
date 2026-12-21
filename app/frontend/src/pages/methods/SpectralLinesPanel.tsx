import { runPageAction } from '../../layout/runPageAction'
import './spectral-lines.css'
import { convertLineUnit } from '../../components/analysisUnits'
import { useConfirmation } from '../../components/ActionConfirmation'
import { AlertTriangle, Check, ChevronDown, ChevronUp, Plus, RotateCcw, SlidersHorizontal, Trash2, X } from 'lucide-react'
import { useCallback, useEffect, useId, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState, type ReactNode, type Ref } from 'react'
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
import { selectedMethodLine } from '../../stores/workbenchRestore'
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
  methodActions,
  invalidLine,
  onCancelEdit,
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
  methodActions: ReactNode
  invalidLine: boolean
  onCancelEdit: () => void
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
  const [listToolsOpen, setListToolsOpen] = useState(false)
  const [resetRevision, setResetRevision] = useState(0)
  const beforeCreate = useRef<string | null>(null)
  const [collection, setCollection] = useState<MethodLineCollection | null>(null)
  const [options, setOptions] = useState<SpectralLineOptions | null>(null)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [draft, setDraft] = useState<SpectralLineInput>(defaultLine)
  const [creating, setCreating] = useState(false)
  const [detectability, setDetectability] = useState<LineDetectability | null>(null)
  const [theory, setTheory] = useState<LineDetectability | null>(null)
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
        const nextId = selectedMethodLine(nextCollection.lines, initialSelection.current ?? lineSelection.current)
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
  // 暂时切换谱线类型时，保留本条草稿中的标准点和内标。只提交当前类型允许的字段。
  const visibleDraft: SpectralLineInput = draft.line_type === 'analysis' ? draft : {
    ...draft, standard_points: [], internal_standard_mode: 'none', internal_standard_line_id: null
  }
  const dirty = creating || lineFormIsDirty(visibleDraft, savedInput)
  const lineIndex = creating ? collection?.lines.length ?? 0 : collection?.lines.findIndex(line => line.id === selectedId) ?? -1
  // 背景内标自动引用唯一参考基线。顶部保存、另存为和单独保存谱线使用相同输入。
  const input = visibleDraft.internal_standard_mode === 'background' && !visibleDraft.background_line_id
    ? { ...visibleDraft, background_line_id: collection?.lines.find((line) => line.line_type === 'baseline' && line.enabled)?.id ?? null }
    : visibleDraft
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

  // 已有检出结果按实际波长计算。仅当两个波长不同时补查理论位置，保留原转角归属。
  const separatePosition = draft.actual_wavelength_nm != null && draft.actual_wavelength_nm !== draft.wavelength_nm
  useLayoutEffect(() => {
    setTheory(null)
    if (!visible || !separatePosition || selected?.line_type === 'baseline' || !Number.isFinite(draft.wavelength_nm)) return
    let current = true
    const timer = window.setTimeout(() => {
      void api.detectLine(token, methodId, {
        line_id: creating ? undefined : selected?.id,
        new_line_angle_deg: creating ? draft.new_line_angle_deg : undefined,
        wavelength_nm: draft.wavelength_nm,
        actual_wavelength_nm: draft.wavelength_nm,
        scan_width_points: draft.scan_width_points
      }).then(result => { if (current) setTheory(result) }).catch(() => {
        if (current) setTheory({ detectable: false, message: '理论落点查询失败', reason_code: 'unavailable' })
      })
    }, 220)
    return () => { current = false; window.clearTimeout(timer) }
  }, [visible, separatePosition, creating, selected, draft.new_line_angle_deg, draft.wavelength_nm, draft.scan_width_points, methodId, token])

  const updateDraft = <K extends keyof SpectralLineInput>(key: K, value: SpectralLineInput[K]) =>
    setDraft((previous) => ({ ...previous, [key]: value }))
  const hasUnsavedInput = () => dirty || Boolean(workbench.current?.querySelector(
    '.spectral-editor-surface [data-numeric-input]:invalid:not(:disabled)'
  ))
  const confirmDiscard = () => confirm({
    title: '放弃未保存的修改', message: '谱线有未保存的修改，确定放弃并继续？',
    confirmLabel: '放弃修改', cancelLabel: '继续编辑',
  })
  const edit = async (line: SpectralLine, reveal = false) => {
    if (line.id === selectedId && !creating) return
    if (busy || (hasUnsavedInput() && !await confirmDiscard())) return
    if (reveal) {
      setListCollapsed(false)
      revealLine(line.id, true)
    }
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
    const next = convertLineUnit(defaultLine(), conditions?.analysis_unit ?? collection.lines.find(line => line.line_type === 'baseline')?.unit ?? 'ug/g')
    beforeCreate.current = selectedId
    setCreating(true)
    setError(null)
    setSelectedId(null)
    setDraft(next)
    setDetectability(null)
  }

  const cancelEdit = () => {
    const original = creating ? collection?.lines.find(line => line.id === beforeCreate.current) : selected
    setCreating(false)
    setSelectedId(original?.id ?? null)
    setDraft(original ? lineToInput(original) : defaultLine())
    setDetectability(original?.detectability ?? null)
    setError(null)
    // 重新挂载，清除没有写入数值草稿的无效输入。
    setResetRevision(value => value + 1)
  }
  useLayoutEffect(() => {
    if (resetRevision) onCancelEdit()
  }, [resetRevision, onCancelEdit])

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
      standard_points: lineType === 'analysis' && !previous.standard_points.length
        ? convertLineUnit(defaultLine(), previous.unit).standard_points
        : previous.standard_points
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
  const manualAngles = conditions?.angle_exposures.every(angle => Array.isArray(angle.line_ids))
    ? conditions.angle_exposures.map(angle => angle.angle_deg) : []
  const editing = creating || (!!selected && !isBaseline)

  return (
    <div ref={workbench} style={visible ? undefined : { display: 'none' }}
      className={`spectral-workbench ${listCollapsed ? 'list-collapsed' : ''}`} data-testid="spectral-lines-panel">
      <div className="surface spectral-actions" role="group" aria-label="谱线操作">
        {canWrite && !copying && <>
          <button className="secondary-button" onClick={beginCreate} disabled={busy || !collection || creating}>
            <Plus size={15} />增加谱线
          </button>
          <button className="secondary-button" onClick={() => selected && remove(selected)} disabled={busy || !selected || isBaseline}>
            <Trash2 size={14} />删除谱线
          </button>
          <button className="secondary-button" title="将实际波长复位到理论波长"
            disabled={busy || !editing || !separatePosition} onClick={() => updateDraft('actual_wavelength_nm', draft.wavelength_nm)}>
            <RotateCcw size={14} />复位谱线
          </button>
          <span className="spectral-action-separator" aria-hidden="true" />
          <button className="secondary-button" onClick={save} disabled={busy || !editing || (!dirty && !invalidLine) || !detectability?.detectable ||
            (creating && manualAngles.length > 1 && draft.new_line_angle_deg == null)}
            title="确定当前谱线草稿。点击保存可同时保存方法和谱线。">
            <Check size={15} />确定
          </button>
          <button className="secondary-button" onClick={cancelEdit} disabled={busy || (!dirty && !invalidLine)}
            title="撤销本条谱线尚未确定的修改"><X size={14} />取消</button>
        </>}
        {listCollapsed && <button className="secondary-button" aria-controls="method-spectral-list"
          onClick={() => setListCollapsed(false)}><SlidersHorizontal size={14} />展开谱线清单</button>}
        <div className="method-actions">{methodActions}</div>
      </div>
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
        toolsOpen={listToolsOpen}
        onToggleTools={() => setListToolsOpen(open => !open)}
        listActions={<div className="line-toolbar">
          <button className="secondary-button spectral-list-toggle" aria-controls="method-spectral-list"
            onClick={() => setListCollapsed(true)}>
            <SlidersHorizontal size={14} />收起清单
          </button>
          {selected && !isBaseline && canWrite && !copying && <>
            <button className="icon-button compact" title="上移" onClick={() => move(selected, -1)}
              disabled={busy || movable[0]?.id === selected.id}><ChevronUp size={16} /></button>
            <button className="icon-button compact" title="下移" onClick={() => move(selected, 1)}
              disabled={busy || movable[movable.length - 1]?.id === selected.id}><ChevronDown size={16} /></button>
          </>}
        </div>}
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
        onFollow={line => void edit(line, true)}
        manualAngles={manualAngles}
        key={`${creating ? 'new' : selectedId}:${resetRevision}`}
        invalidFields={invalidFields}
        errorId={errorId}
        singleFrameExposure={conditions?.storage_profile === 'legacy_specdirect_202'}
        importedStandards={importedStandards}
        exposureEnabled={(conditions?.exposure_mode ?? collection?.exposure_mode) === 'line_interval'}
        frameCount={conditions?.frame_count ?? collection?.frame_count ?? 20}
        meanRange={conditions?.angle_exposures.find(row => row.angle_deg === detectability?.angle_deg)}
        creating={creating}
        selected={selected}
        isBaseline={isBaseline}
        canWrite={canWrite && !busy}
        busy={busy}
        draft={visibleDraft}
        setLineType={setLineType}
        updateDraft={updateDraft}
        options={options}
        setDraft={setDraft}
        detectability={detectability}
        theoreticalPosition={separatePosition ? theory : detectability}
        backgroundLines={backgroundLines}
        alignmentLines={alignmentLines}
        internalLines={internalLines}
      />
    </div>
  )
}
