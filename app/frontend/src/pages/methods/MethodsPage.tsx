import { OpenLegacyFile, type OpenedMethods } from '../../components/OpenLegacyFile'
import { PageFileActions } from '../../components/PageFileActions'
import { saveFile } from '../../platform/files'
import './method-conditions.css'
import { PageHeading } from '../../components/PageHeading'
import { useConfirmation } from '../../components/ActionConfirmation'
import {
  AlertTriangle,
  Check,
  CircleCheck,
  DatabaseBackup,
  Download,
  Pencil,
  PlayCircle,
  Plus,
  Printer,
  RefreshCw,
  Save,
  SlidersHorizontal,
  Trash2,
  X
} from 'lucide-react'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { api, type AuthUser, type CurrentMethodState } from '../../api'
import { MethodExcitation } from './MethodExcitation'
import { MethodAngles } from './MethodAngles'
import { MethodGeometry } from './MethodGeometry'
import { MethodPrintPanel } from './MethodPrintPanel'
import { MethodQuality } from './MethodQuality'
import { SpectralLinesPanel } from './SpectralLinesPanel'
import type { MethodShortcutRequest } from './methodShortcuts'
import { describeMethodFile, OpenMethodDialog, openPublishedMethod } from './OpenMethodDialog'
import type { WorkbenchIdentity } from '../../stores/workbenchStore'
import type { GuardNavigation, RegisterDirtyGuard } from '../../layout/navigationGuard'
import { useMethodDraft } from './useMethodDraft'
import { useMethodLibrary, viewForSection } from './useMethodLibrary'

export function MethodsPage({
  token,
  userId,
  permissionsKey,
  methodVersionId,
  currentUser,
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
  const library = useMethodLibrary({
    userId, permissionsKey, methodVersionId, token, initialSection, explicitInitialSection, navigationId,
    onViewChange, onCurrentMethodChange, guardNavigation
  })
  const {
    selected, selectedVersion, selectedId, selectedLineId, setSelectedLineId, methods, options, editorSection,
    allowAutoRequests, methodBusy, lineBusy, busy, setBusy, setLineBusy, ready, loadError, chooseSection, run, load
  } = library
  const {
    conditions, baseline, conditionProblem, draftMethodId, currentCalibration, currentLayout,
    storedIssues, issues, hasIssue, saveError, showSaveError, clearErrors,
    editor, lineEditor, lineEditorRevision, invalidLine, invalidConditions, trackInvalidNumbers,
    lineDirty, setLineDirty, localEdits, unsaved, formDirty, readDirtyGuard, clearLocalEdits,
    composer, composerName, setComposerName, beginComposer, cancelComposer,
    setCondition, changeCalibration, collectEdits
  } = useMethodDraft(library, registerDirtyGuard, onToast)
  const canWrite = currentUser.permissions.includes('methods.write')
  const canExport = currentUser.permissions.includes('methods.read')
  const [actionsTarget, setActionsTarget] = useState<HTMLDivElement | null>(null)
  const handledShortcut = useRef<number | null>(null)
  const [openingMethod, setOpeningMethod] = useState(false)
  const [openError, setOpenError] = useState<string | null>(null)

  const notifyError = (error: unknown) => onToast(error instanceof Error ? error.message : '方法操作失败')
  const refresh = () => void guardNavigation(readDirtyGuard, () => {
    void run(request => load({ request }), ok => {
      if (ok) clearLocalEdits()
    }, notifyError)
  })

  function chooseMethod(id: number) {
    if (id === selectedId) return
    void guardNavigation(readDirtyGuard, () => {
      library.chooseMethod(id)
      clearLocalEdits()
    })
  }

  useEffect(() => {
    if (!shortcut || handledShortcut.current === shortcut.id || !ready) return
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
    beginComposer(nextComposer)
  }, [shortcut, ready, busy, canWrite, selected, draftMethodId, composer, beginComposer, onShortcutHandled, onToast])

  function openSelectedMethod(id: number) {
    if (!canWrite || busy) return
    const reportError = openingMethod ? setOpenError : onToast
    const blocked = switchBlockedReason?.()
    if (blocked) return reportError(blocked)
    void guardNavigation(readDirtyGuard, () => {
      void run(async () => {
        const currentBlock = switchBlockedReason?.()
        if (currentBlock) throw new Error(currentBlock)
        setOpenError(null)
        return openPublishedMethod(token, id)
      }, async opened => {
        clearLocalEdits()
        const refreshed = await library.acceptOpened(opened)
        if (refreshed === null) return
        setOpeningMethod(false)
        onToast(refreshed ? '当前方法已打开' : '方法已打开，状态刷新失败，请刷新页面')
      }, error => reportError(error instanceof Error ? error.message : '打开方法失败，请重试'))
    })
  }

  async function reloadAfterWrite(message: string, preferredId?: number) {
    const refreshed = await load({ preferredId })
    if (refreshed !== null) onToast(refreshed ? message : message + '，列表刷新失败，请重新读取')
  }

  async function exportMethods(scope: 'method' | 'library') {
    const method = scope === 'method' ? selected : null
    if (!canExport || busy || !methods.length || (scope === 'method' && !method)) return
    if ((localEdits || formDirty) && !await confirm({
      title: '还有未保存的修改',
      message: '文件只包含已写入数据库的版本。要包含当前编辑的内容，请先取消并保存方法。',
      confirmLabel: method ? '导出已存版本' : '备份已存版本'
    })) return
    const name = method?.name ?? '方法库-' + new Date().toLocaleString('zh-CN', { hour12: false }).replace(/[ /:]/g, '-')
    await run(async request => {
      const blob = await api.exportMethodFile(token, method?.id)
      return saveFile(blob, name + '.mtd', request.valid)
    }, path => onToast(path ? `${method ? '方法已导出' : '方法库已备份'}：${path}` : '已取消保存'), notifyError)
  }

  async function readMethodFile(result: OpenedMethods) {
    const keepEdits = localEdits || Boolean(composer)
    const refreshed = keepEdits ? await library.appendImports() : await load({ preferredId: result.method_ids[0] })
    if (refreshed === null) return
    if (!refreshed) throw new Error('方法文件已读取，请刷新方法列表')
    onToast(describeMethodFile(result) + (keepEdits ? '当前编辑内容已保留。' : ''))
  }

  function saveMethod() {
    if (!canWrite || !selected || busy || composer) return
    const edits = collectEdits()
    if (!edits) return
    clearErrors()
    void run(() => api.saveMethod(token, selected.id, edits), async saved => {
      if (saved.version?.id === selectedVersion?.id) return reloadAfterWrite('方法已保存，无修改')
      clearLocalEdits()
      library.acceptMethod(saved)
      await reloadAfterWrite(saved.is_current && saved.status === 'active' ? '方法已保存，当前方法已更新' : '方法已保存，可打开使用')
    }, showSaveError)
  }

  function submitComposer(event: FormEvent) {
    event.preventDefault()
    if (!canWrite || !composer || !composerName.trim() || busy) return
    const copying = composer === 'copy'
    const edits = copying ? collectEdits() : null
    if (copying && (!edits || !selected)) return
    void guardNavigation(() => !copying && localEdits ? readDirtyGuard() : null, () => {
      void run(() => {
        clearErrors()
        return copying && selected && edits
          ? api.copyMethod(token, selected.id, composerName, edits)
          : api.createMethod(token, { name: composerName })
      }, async created => {
        clearLocalEdits()
        library.acceptMethod(created)
        const refreshed = await load({ preferredId: created.id })
        if (refreshed === null) return
        onToast(!refreshed ? '方法已创建，列表刷新失败，请重新读取'
          : copying ? '方法副本已创建，请核对后保存' : '新方法已创建，请配置后保存')
      }, error => {
        if (copying) showSaveError(error)
        else onToast(error instanceof Error ? error.message : '创建方法失败')
      })
    })
  }

  async function deleteMethod() {
    if (!selected || !canWrite || busy || composer) return
    if (!await confirm({
      title: '删除方法',
      message: '确认删除方法“' + selected.name + '”？历史版本仍会保留。' + (localEdits ? '未保存的修改将一并放弃。' : ''),
      confirmLabel: '删除'
    })) return
    await run(() => api.deleteMethod(token, selected.id), async () => {
      clearLocalEdits()
      await reloadAfterWrite('方法已删除，历史版本已保留')
    }, notifyError)
  }

  const saveButton = canWrite && selected && (
    <button
      className="primary-button"
      onClick={saveMethod}
      disabled={busy || Boolean(composer) || selected.status === 'deleted' || Boolean(conditionProblem) || !conditions}
    >
      <Save size={15} />
      保存
    </button>
  )

  const workbench = (
    <div
      className="page-content methods-page refined-page"
      data-testid="methods-page"
      data-navigation-view={viewForSection(editorSection)}
    >
      {canWrite && openingMethod && <OpenMethodDialog token={token} methods={methods} selectedId={selectedId} busy={busy} error={openError}
        onOpen={id => void openSelectedMethod(id)} onCancel={() => setOpeningMethod(false)} onBusyChange={setBusy}
        onImported={async result => {
          if (await library.appendImports() && !result) onToast('方法已加入列表，请选择要打开的已保存方法')
        }} />}
      {(editorSection !== 'lines' || !selected || !conditions) && (
        <section className="surface method-action-bar method-context-bar">
          <div className="method-context-main">
            <div className="method-picker">
              <select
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
                <span className={`version-chip ${selectedVersion?.state}`}
                  data-pending={editorSection === 'conditions' ? unsaved : undefined}>
                  {editorSection === 'conditions' && (unsaved
                    ? <Pencil size={13} aria-hidden="true" />
                    : <CircleCheck size={14} aria-hidden="true" />)}
                  {unsaved ? '待保存' : '已保存'}
                </span>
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
                  {saveButton}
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
                    onClick={() => void deleteMethod()}
                    disabled={busy || Boolean(composer)}
                  >
                    <Trash2 size={15} />
                  </button>
                </>
              )}
            </div>
            <div className="method-library-actions file-actions">
              <OpenLegacyFile onBusyChange={setBusy} token={token} purpose="methods" label="打开方法文件" disabled={busy}
                onMethods={canWrite ? readMethodFile : undefined} onOpened={async result => {
                  if (unsaved || formDirty || lineDirty) {
                    if (await library.appendImports()) onToast('方法已加入列表，当前未保存的编辑内容已保留')
                  } else if (await load({ preferredId: result.method_ids[0] })) {
                    onToast('方法库已打开，请从列表选择要使用的方法')
                  }
                }} />
              <button className="secondary-button" onClick={refresh} disabled={busy}>
                <RefreshCw size={16} />
                刷新
              </button>
              {canWrite && (
                <button
                  className={selected ? 'secondary-button' : 'primary-button'}
                  disabled={busy || Boolean(composer)}
                  onClick={() => beginComposer('create')}
                >
                  <Plus size={16} />
                  新建方法
                </button>
              )}
            </div>
          </div>
        </section>
      )}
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
          <button type="button" className="icon-button" title="取消" disabled={busy} onClick={cancelComposer}>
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
                  invalidLine={invalidLine}
                  onCancelEdit={trackInvalidNumbers}
                  methodActions={editorSection === 'lines' && <>
                    <span className="spectral-method-name" title={selected.name}>{selected.name}</span>
                    {unsaved && <span className="version-chip draft">待保存</span>}
                    {saveButton}
                  </>}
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
                  canWrite={canWrite && ready && !methodBusy}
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
      <PageHeading title="光谱方法" icon="conditions" actionsRef={setActionsTarget} navigation={selected && conditions && (
        <nav className="page-heading-switcher method-editor-tabs" aria-label="方法视图">
          <button type="button" aria-current={editorSection === 'conditions' ? 'page' : undefined}
            onClick={() => chooseSection('conditions')}>
            方法管理与参数
          </button>
          <button type="button" aria-current={editorSection === 'lines' ? 'page' : undefined}
            onClick={() => chooseSection('lines')}>
            分析谱线 <span className="method-line-count">{selectedVersion?.lines?.filter(line => !line.reference_baseline).length ?? 0}</span>
          </button>
          <button type="button" aria-current={editorSection === 'print' ? 'page' : undefined}
            onClick={() => chooseSection('print')}>
            <Printer size={13} aria-hidden="true" />
            预览与打印
          </button>
        </nav>
      )} />
      {canExport && actionsTarget && <PageFileActions target={actionsTarget}>
        <button type="button" className="secondary-button" disabled={busy || !selected || Boolean(composer)}
          title="导出所选方法已入库的草稿和历史版本（新版 .mtd）" onClick={() => void exportMethods('method')}>
          <Download size={15} />导出方法
        </button>
        <button type="button" className="secondary-button" disabled={busy || !methods.length || Boolean(composer)}
          title="备份全部未删除的方法，包括停用方法、已入库的草稿和历史版本" onClick={() => void exportMethods('library')}>
          <DatabaseBackup size={15} />备份方法库
        </button>
      </PageFileActions>}
      {workbench}
    </>
  )
}
