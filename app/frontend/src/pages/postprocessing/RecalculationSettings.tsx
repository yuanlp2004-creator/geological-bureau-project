import { useMemo } from 'react'
import { Search } from 'lucide-react'
import type { PostProcessingRecalculationOptions } from '../../api/postprocessing'
import { calculationProfileLabel } from '../../components/calculationProfile'
import { FormFeedback, type useFormFeedback } from '../../components/FormFeedback'
import { fitModes, standardCurveLineLabel } from '../analysis/StandardCurveWorkspace'
import { ViewerDialog } from '../spectra/ViewerDialog'
import type { RecalculationSelection, SelectionChange } from './recalculationSelection'
import { formatMeasureTime } from './formatting'
import type { useRecalculationCatalog } from './useRecalculationCatalog'

type Source = PostProcessingRecalculationOptions['sources'][number]

function sourceLabel(source: Source) {
  if (source.kind !== 'sample') return source.label || source.id
  const task = source.task_id == null ? source.id : `任务 #${source.task_id}`
  const repeat = source.repeat_index == null ? '' : ` · 重复 ${source.repeat_index + 1}`
  const original = source.original_name && source.original_name !== source.label ? `（原 ${source.original_name}）` : ''
  return `${source.label || '未编号'}${original} · ${task}${repeat}`
}

type Props = {
  unloaded: { sources: string[]; curves: number[] }
  pagination: ReturnType<typeof useRecalculationCatalog>['pagination']
  options: PostProcessingRecalculationOptions
  selection: RecalculationSelection
  emptyMessage: string
  change: (change: SelectionChange) => void
  sourceQuery: string
  setSourceQuery: (query: string) => void
  availableCurves: PostProcessingRecalculationOptions['curve_snapshots']
  toggleCurve: (curve: Props['availableCurves'][number]) => void
  confirmation: { records: string[]; checked: boolean; set: (checked: boolean) => void }
  feedback: ReturnType<typeof useFormFeedback>
  onClose: () => void
}

export function RecalculationSettings({
  options, selection, change, emptyMessage, sourceQuery, setSourceQuery, availableCurves, toggleCurve,
  confirmation, feedback: recalculateFeedback, onClose, pagination, unloaded
}: Props) {
  const { records: confirmationRecords, checked: allowOlderMethod, set: confirm } = confirmation
  const { methodVersionId, profile, selectedSources, selectedCurves } = selection
  const { loadPage, loadingPage, curvePages } = pagination
  const curveKey = `${methodVersionId}:${profile}`
  const beforeCurve = curveKey in curvePages ? curvePages[curveKey] : options.next_curve
  const methodNames = useMemo(() => new Map(options.methods.map(method => [
    method.method_version_id, `${method.name} · v${method.version} · #${method.method_id}`,
  ])), [options.methods])
  const filteredSources = useMemo(() => {
    const query = sourceQuery.trim().toLocaleLowerCase()
    if (!query) return options.sources
    return options.sources.filter((source) =>
      [source.id, source.label, source.kind, source.source_sha256, source.measure_time].some((value) =>
        value?.toLocaleLowerCase().includes(query)
      )
    )
  }, [options.sources, sourceQuery])
  const selectVisible = (invert: boolean) =>
    change({ type: 'sources', ids: filteredSources.map(source => source.id), invert })
  const selectCurves = (invert: boolean) => change({ type: 'curves', available: availableCurves, invert })

  return <ViewerDialog title="重算设置"
    onClose={onClose} onChangeCapture={recalculateFeedback.clear}>
    <div className="recalculation-settings-body" role="region" aria-label="重算设置内容" tabIndex={0}>
      <FormFeedback feedback={recalculateFeedback} />
      <div className="postprocessing-version-grid">
        <label className="field">
          <span>方法版本</span>
          <select
            {...recalculateFeedback.field('method_version_id')}
            aria-label="方法版本"
            value={methodVersionId ?? ''}
            onChange={event => change({ type: 'method', id: event.target.value ? Number(event.target.value) : undefined })}
          >
            <option value="">请选择</option>
            {options.methods.map((method) => (
              <option key={method.method_version_id} value={method.method_version_id}>
                {methodNames.get(method.method_version_id)}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>计算模式</span>
          <select
            {...recalculateFeedback.field('calculation_profile')}
            aria-label="计算模式"
            value={profile}
            onChange={event => change({ type: 'profile', profile: event.target.value as typeof profile })}
          >
            <option value="legacy_2_0_2">{calculationProfileLabel('legacy_2_0_2')}</option>
            <option value="modern_v1">{calculationProfileLabel('modern_v1')}</option>
          </select>
        </label>
      </div>

      <div className="recalculation-settings-lists">
        <div {...recalculateFeedback.field('source_record_ids')} className="postprocessing-list-section">
          <div className="postprocessing-list-heading">
            <div>
              <strong>{selection.intensityFile ? '源记录 · 使用文件强度' : '源记录'}</strong>
              <span>
                {selectedSources.length} / {options.sources.length}
              </span>
            </div>
            {filteredSources.length > 1 && <div>
              <button type="button" onClick={() => selectVisible(false)}>
                全选
              </button>
              <button type="button" onClick={() => selectVisible(true)}>
                反选
              </button>
            </div>}
          </div>
          <label className="postprocessing-search compact">
            <Search size={13} />
            <input
              value={sourceQuery}
              onChange={(event) => setSourceQuery(event.target.value)}
              placeholder="筛选重算源记录"
              aria-label="筛选重算源记录"
            />
          </label>
          <div className="postprocessing-choice-list sources">
            {unloaded.sources.length > 0 && <button type="button" className="secondary-button"
              onClick={() => change({ type: 'sources', ids: unloaded.sources, invert: true })}>
              取消选择未加载的 {unloaded.sources.length} 条记录</button>}
            {options.next_result && <button type="button" className="secondary-button" disabled={loadingPage}
              onClick={() => void loadPage({ page: 'results', before_result: options.next_result })}>加载更早的 PDT</button>}
            {options.next_sample && <button type="button" className="secondary-button" disabled={loadingPage}
              onClick={() => void loadPage({ page: 'samples', before_sample: options.next_sample })}>加载更早的样品</button>}
            {filteredSources.length === 0 && <div className="postprocessing-empty">没有可选的重算源记录</div>}
            {filteredSources.map((source) => (
              <label
                className={`postprocessing-choice ${selectedSources.includes(source.id) ? 'selected' : ''}`}
                key={source.id}
              >
                <input
                  type="checkbox"
                  checked={selectedSources.includes(source.id)}
                  onChange={() => change({ type: 'sources', ids: [source.id], invert: true })}
                />
                <span>
                  <strong title={sourceLabel(source)}>{sourceLabel(source)}</strong>
                  <small>{source.kind === 'result' ? '结果' : methodNames.get(source.method_version_id ?? 0) ?? '样品'} · {formatMeasureTime(source.measure_time)}</small>
                </span>
              </label>
            ))}
          </div>
        </div>

        <div {...recalculateFeedback.field('curve_snapshot_ids')} className="postprocessing-list-section">
          <div className="postprocessing-list-heading">
            <div>
              <strong>重算曲线</strong>
              <span>
                {selectedCurves.length} / {availableCurves.length}
              </span>
            </div>
            {availableCurves.length > 1 && <div>
              <button type="button" onClick={() => selectCurves(false)}>
                全选
              </button>
              <button type="button" onClick={() => selectCurves(true)}>
                反选
              </button>
            </div>}
          </div>
          <div className="postprocessing-choice-list curves">
            {unloaded.curves.length > 0 && <button type="button" className="secondary-button"
              onClick={() => change({ type: 'restore', selection: {
                ...selection, selectedCurves: selectedCurves.filter(id => !unloaded.curves.includes(id)),
              } })}>取消选择未加载的 {unloaded.curves.length} 条曲线</button>}
            {beforeCurve && methodVersionId && <button type="button" className="secondary-button" disabled={loadingPage}
              onClick={() => void loadPage({ page: 'curves', before_curve: beforeCurve,
                method_version_id: methodVersionId, calculation_profile: profile })}>加载此方法更早的曲线</button>}
            {availableCurves.length === 0 && (
              <div className="postprocessing-empty">{emptyMessage}</div>
            )}
            {availableCurves.map((curve) => (
              <label
                className={`postprocessing-choice ${selectedCurves.includes(curve.id) ? 'selected' : ''}`}
                key={curve.id}
              >
                <input
                  type="checkbox"
                  checked={selectedCurves.includes(curve.id)}
                  onChange={() => toggleCurve(curve)}
                />
                <span>
                  <strong>{curve.element && curve.wavelength_nm != null
                    ? standardCurveLineLabel({ element: curve.element, wavelength_nm: curve.wavelength_nm }) + ' nm'
                    : '标准曲线'} · {curve.curve_source === 'method_standards' ? '方法标准点' : `快照 #${curve.id}`}</strong>
                  <small>{curve.fit_mode === 'linear' ? '直线拟合' : fitModes[curve.fit_mode]} · {curve.coordinate_type === 'normal' ? '普通坐标' : '对数坐标'}</small>
                </span>
              </label>
            ))}
          </div>
        </div>
      </div>
    </div>
    <footer className="recalculation-settings-footer">
      {confirmationRecords.length > 0 && <label className="checkbox-row">
        <input {...recalculateFeedback.field('allow_older_method')} type="checkbox" checked={allowOlderMethod}
          onChange={event => confirm(event.target.checked)} />
        <span>已核对方法修改，允许重算较旧 PDT（记录此确认）<br />{confirmationRecords.join('、')}</span>
      </label>}
      <button type="button" className="primary-button" onClick={onClose}>确定</button>
    </footer>
  </ViewerDialog>
}
