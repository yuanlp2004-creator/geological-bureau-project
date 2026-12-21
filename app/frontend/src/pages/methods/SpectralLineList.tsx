import { ChevronDown, ChevronFirst, ChevronLast, ChevronLeft, ChevronRight, Search, SlidersHorizontal, ArrowDownAZ, ArrowDownNarrowWide } from 'lucide-react'
import { type ReactNode, Fragment, useLayoutEffect, useRef, useState } from 'react'
import {
  type CcdLayoutOption,
  type MethodLineCollection,
  type SpectralLine
} from '../../api'
import { lineTypeLabel } from './spectralLineDraft'
import {
  buildBatchPreviewSummary, ccdLabel, defaultSpectralLineFilters, lineDetectionReason, type SpectralLineFilters
} from './spectralLineFilters'

type LineLocation = { id: string; focus: boolean }

function wavelengthText(range: [number, number] | null) {
  if (!range) return '—'
  const [start, end] = range
  return start === end ? `${start.toFixed(4)} nm` : `${start.toFixed(4)}–${end.toFixed(4)} nm`
}

function BatchPreview({ summary, onClear }: { summary: ReturnType<typeof buildBatchPreviewSummary>; onClear: () => void }) {
  return (
    <section className="spectral-batch-preview" data-testid="spectral-batch-preview" aria-label="批量预览">
      <div className="spectral-preview-heading">
        <strong>已勾选 {summary.totalCount} 条</strong>
        <button type="button" onClick={onClear}>清空勾选</button>
      </div>
      <p>只读预览（不执行批量修改）</p>
      <p>列表外 {summary.offListCount} 条 · 理论波长 {wavelengthText(summary.wavelengthRange)}</p>
      <p>基线 {summary.byType.baseline} · 分析 {summary.byType.analysis} · 内标 {summary.byType.internal_standard} · 定位 {summary.byType.positioning}</p>
      <p>可检出 {summary.detectableCount} · 未检出 {summary.undetectableCount}</p>
      {summary.offListCount > 0 && <p>列表外元素 {summary.offListElements.join('、')} · {wavelengthText(summary.offListWavelengthRange)}</p>}
    </section>
  )
}

// 父页面统一持有草稿、选中项和请求状态。
type PanelProps = {
  listCollapsed: boolean
  collection: MethodLineCollection | null
  canWrite: boolean
  toolsOpen: boolean
  onToggleTools: () => void
  listActions: ReactNode
  busy: boolean
  sortBy: (key: "element" | "wavelength_nm") => void
  movable: SpectralLine[]
  selectedId: string | null
  creating: boolean
  edit: (line: SpectralLine) => void
  visibleLines: SpectralLine[]
  filters: SpectralLineFilters
  setFilters: (filters: SpectralLineFilters) => void
  ccdLayout?: CcdLayoutOption
  batchSelectedIds: ReadonlySet<string>
  toggleBatchSelection: (id: string) => void
  clearBatchSelection: () => void
  location: LineLocation | null
  onLocate: (id: string) => void
}

export function SpectralLineList({
  listCollapsed,
  collection,
  canWrite,
  toolsOpen,
  onToggleTools,
  listActions,
  busy,
  sortBy,
  movable,
  selectedId,
  creating,
  edit,
  visibleLines,
  filters,
  setFilters,
  ccdLayout,
  batchSelectedIds,
  toggleBatchSelection,
  clearBatchSelection,
  location,
  onLocate,
}: PanelProps) {
  const list = useRef<HTMLDivElement>(null)
  const surface = useRef<HTMLElement>(null)
  const [filtersOpen, setFiltersOpen] = useState(false)
  const baseline = visibleLines.find(line => line.line_type === 'baseline')
  const rows = visibleLines.filter(line => line.line_type !== 'baseline')
  const current = rows.findIndex(line => line.id === selectedId)
  const steps = [
    { icon: ChevronFirst, label: '第一条谱线', index: 0 },
    { icon: ChevronLeft, label: '上一条谱线', index: current - 1 },
    { icon: ChevronRight, label: '下一条谱线', index: current + 1 },
    { icon: ChevronLast, label: '最后一条谱线', index: rows.length - 1 }
  ]
  const advanced = [filters.lineType, filters.ccdFilter, filters.angleFilter, filters.statusFilter].some(value => value !== 'all')
  const handledLocation = useRef<LineLocation | null>(null)
  const lines = collection?.lines ?? []
  const ccdIndices = new Set(lines.flatMap(line => line.detectability?.ccd_index ?? []))
  const angles = new Set(lines.flatMap(line => line.detectability?.angle_deg ?? []))
  if (filters.ccdFilter !== 'all' && filters.ccdFilter !== 'unassigned') ccdIndices.add(Number(filters.ccdFilter))
  if (filters.angleFilter !== 'all' && filters.angleFilter !== 'undetermined') angles.add(Number(filters.angleFilter))
  const filtering = advanced || !!filters.query
  const batch = buildBatchPreviewSummary(lines, visibleLines, batchSelectedIds)
  const setFilter = <K extends keyof SpectralLineFilters,>(key: K, value: SpectralLineFilters[K]) =>
    setFilters({ ...filters, [key]: value })

  useLayoutEffect(() => {
    const container = list.current
    if (listCollapsed || !container || !surface.current) return
    const request = location !== handledLocation.current ? location : null
    handledLocation.current = location
    const id = request?.id ?? selectedId
    const card = Array.from(surface.current.querySelectorAll<HTMLButtonElement>('.spectral-line-card'))
      .find(button => button.dataset.lineId === id)
    if (!card) return
    if (request?.focus) {
      card.focus({ preventScroll: true })
      card.scrollIntoView({ block: 'nearest', inline: 'nearest' })
      return
    }
    if (!container.contains(card)) return
    const row = card.getBoundingClientRect()
    const viewport = container.getBoundingClientRect()
    if (row.top < viewport.top) container.scrollTop += row.top - viewport.top
    else if (row.bottom > viewport.bottom) container.scrollTop += row.bottom - viewport.bottom
  }, [listCollapsed, location, selectedId, visibleLines])

  return (
    <section ref={surface} className="surface spectral-list-surface" id="method-spectral-list" hidden={listCollapsed}>
      <div className="spectral-steps" role="group" aria-label="切换谱线">
        {steps.map(({ icon: Icon, label, index }, i) => (
          <Fragment key={label}>
            {i === 2 && <button type="button" className="spectral-position" aria-label="搜索与整理谱线"
              title="搜索、筛选、排序和参考基线" aria-expanded={toolsOpen} onClick={onToggleTools}>
              {creating || current < 0 ? '–' : current + 1} / {rows.length}<ChevronDown size={12} />
            </button>}
            <button type="button" className="secondary-button" aria-label={label} title={label}
              onClick={() => edit(rows[index])} disabled={busy || index === current || !rows[index]}>
              <Icon size={15} />
            </button>
          </Fragment>
        ))}
      </div>
      {toolsOpen && listActions}
      {(toolsOpen || filtering) && (
        <div className="spectral-search-filters">
          <div className="spectral-search-row">
            <label className="spectral-search-field">
              <Search size={15} aria-hidden="true" />
              <input type="search" aria-label="搜索谱线" placeholder="元素、波长或 ID" value={filters.query}
                onChange={event => setFilter('query', event.target.value)} />
            </label>
            <button type="button" className="icon-button compact" aria-label="筛选谱线" title="筛选谱线"
              aria-expanded={filtersOpen} data-filtered={advanced || undefined} onClick={() => setFiltersOpen(!filtersOpen)}>
              <SlidersHorizontal size={15} />
            </button>
          </div>
          {filtersOpen && <div className="spectral-filter-grid">
            <label>谱线类型
              <select aria-label="按谱线类型筛选" value={filters.lineType}
                onChange={event => setFilter('lineType', event.target.value as SpectralLineFilters['lineType'])}>
                <option value="all">全部</option>
                {Object.entries(lineTypeLabel).map(([type, label]) => <option value={type} key={type}>{label}</option>)}
              </select>
            </label>
            <label>CCD
              <select aria-label="按 CCD 筛选" value={filters.ccdFilter}
                onChange={event => setFilter('ccdFilter', event.target.value as SpectralLineFilters['ccdFilter'])}>
                <option value="all">全部</option>
                <option value="unassigned">未分配</option>
                {[...ccdIndices].sort((a, b) => a - b).map(index => <option value={index} key={index}>{ccdLabel(ccdLayout, index)}</option>)}
              </select>
            </label>
            <label>角位
              <select aria-label="按角位筛选" value={filters.angleFilter}
                onChange={event => setFilter('angleFilter', event.target.value as SpectralLineFilters['angleFilter'])}>
                <option value="all">全部</option>
                <option value="undetermined">未确定</option>
                {[...angles].sort((a, b) => a - b).map(angle => <option value={angle} key={angle}>{angle}°</option>)}
              </select>
            </label>
            <label>检出状态
              <select aria-label="按检出状态筛选" value={filters.statusFilter}
                onChange={event => setFilter('statusFilter', event.target.value as SpectralLineFilters['statusFilter'])}>
                <option value="all">全部</option>
                <option value="undetectable">未检出</option>
              </select>
            </label>
          </div>}
          {filtering && <div className="spectral-filter-actions">
            <span role="status">显示 {visibleLines.length} / {lines.length} 条</span>
            <button type="button" onClick={() => setFilters(defaultSpectralLineFilters)}>重置筛选</button>
          </div>}
          {selectedId != null && !visibleLines.some(line => line.id === selectedId) && (
            <div className="spectral-filter-actions spectral-selected-hidden">
              <span>当前编辑项在筛选结果外</span>
              <button type="button" onClick={() => onLocate(selectedId)}>定位</button>
            </div>
          )}
        </div>
      )}
      {toolsOpen && batch.totalCount > 0 && <BatchPreview summary={batch} onClear={clearBatchSelection} />}
      <div className="spectral-columns">
        <span>序号</span>
        {toolsOpen ? <>
          <button type="button" aria-label="按元素" title="按元素重排全部谱线" onClick={() => sortBy('element')}
            disabled={!canWrite || busy || movable.length < 2}>元素<ArrowDownAZ size={13} /></button>
          <button type="button" aria-label="按波长" title="按理论波长重排全部谱线" onClick={() => sortBy('wavelength_nm')}
            disabled={!canWrite || busy || movable.length < 2}>理论波长<ArrowDownNarrowWide size={13} /></button>
        </> : <><span>元素</span><span>理论波长</span></>}
      </div>
      <div className="spectral-line-list" ref={list}>
        {collection && !rows.length && <p className="spectral-list-empty">
          {movable.length ? '没有符合条件的普通谱线' : '尚未添加谱线'}
        </p>}
        {rows.map(line => {
          const active = line.id === selectedId && !creating
          const title = `${line.element} ${line.wavelength_nm.toFixed(4)} nm`
          const warning = !line.enabled ? '未参与' : line.detectability?.detectable === false ? '未检出' : null
          const kind = line.line_type === 'internal_standard' ? '内标' : line.line_type === 'positioning' ? '定位' : null
          const detail = line.detectability?.detectable
            ? [line.detectability.ccd_label, line.detectability.angle_slot == null ? null : `角度位 ${line.detectability.angle_slot}`].filter(Boolean).join(' / ')
            : lineDetectionReason(line) || '暂无检出结果'
          return (
            <div className="spectral-line-item-row" key={line.id}>
              {toolsOpen && <input type="checkbox" aria-label={`勾选 ${title}`} checked={batchSelectedIds.has(line.id)}
                onChange={() => toggleBatchSelection(line.id)} />}
              <button type="button" className={`spectral-line-card ${active ? 'active' : ''} ${line.enabled ? '' : 'disabled'}`}
                title={[lineTypeLabel[line.line_type], line.critical_band && '关键波段', warning, detail].filter(Boolean).join(' · ')}
                data-line-id={line.id} aria-current={active || undefined} disabled={busy} onClick={() => edit(line)}>
                <span className="line-number">{line.order}</span>
                <strong title={title}><span>{line.element}</span> <span>{line.wavelength_nm.toFixed(4)} nm</span></strong>
                {(warning || toolsOpen) && <span className={`line-badges ${warning ? 'off' : line.critical_band ? 'critical' : ''}`}>
                  {warning ?? (line.critical_band ? '关键' : kind)}
                </span>}
              </button>
            </div>
          )
        })}
      </div>
      {baseline && (toolsOpen || filtering || !movable.length || selectedId === baseline.id) && <div className="spectral-line-item-row spectral-reference">
        {toolsOpen && <input type="checkbox" aria-label={`勾选 基线 ${baseline.wavelength_nm.toFixed(4)} nm`}
          checked={batchSelectedIds.has(baseline.id)} onChange={() => toggleBatchSelection(baseline.id)} />}
        <button type="button" className={`spectral-line-card ${selectedId === baseline.id ? 'active' : ''}`}
          data-line-id={baseline.id} aria-current={selectedId === baseline.id || undefined}
          disabled={busy} onClick={() => edit(baseline)}>
          <strong>参考基线</strong><span>{baseline.wavelength_nm.toFixed(4)} nm</span>
        </button>
      </div>}
    </section>
  )
}
