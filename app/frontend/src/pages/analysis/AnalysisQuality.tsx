import { useEffect, useState } from 'react'
import { api, type AnalysisQcGroup, type AnalysisQcMember, type AnalysisRun } from '../../api'
import { ViewerDialog } from '../spectra/ViewerDialog'
import { groupSampleLabel } from './analysisSampleNames'
import { qcGroupBlocksPublishing, qcGroupReviewed, qcHasInvalidMeasurement } from './standardCurveModel'
import type { useAnalysisRunActions } from './useAnalysisRunActions'

type Props = {
  selected: AnalysisRun
  busy: boolean
  canQuality: boolean
  mutate: ReturnType<typeof useAnalysisRunActions>['mutate']
  token: string
  qcGroups: AnalysisQcGroup[]
  onClose: () => void
}

const reasons = {
  accept: '人工复核后接受当前重复性提示',
  confirmPeak: '人工复核后确认采用该次参考值，计入均值并用于正式报告',
  exclude: '重复测量复核后剔除',
  restore: '恢复原始重复测量',
}

// 重新编号的分析副本按组位置区分同名样品，原批次沿用采集任务。
const groupId = (group: AnalysisQcGroup) => group.sample_group_position ?? group.acquisition_task_id

const needsReview = (member: AnalysisQcMember) =>
  member.included && member.peak_fallback && !member.peak_confirmed && !member.saturated

const invalidReason = (member: AnalysisQcMember) => member.saturated ? '信号饱和' : member.peak_fallback ? null
  : member.invalid_internal_standard ? '内标无效' : member.invalid_peak ? '分析线缺峰' : null

function reading(value: number | null, digits = 5) {
  if (value == null) return '—'
  const magnitude = Math.abs(value)
  return magnitude >= 1e6 || (magnitude > 0 && magnitude < 10 ** -digits)
    ? value.toExponential(5) : value.toFixed(digits)
}

function warningText(warning: AnalysisQcGroup['warnings'][number]) {
  if (warning.threshold == null) return warning.message
  const unit = warning.code === 'analysis_qc_rsd_exceeded' ? '%' : ''
  return `${warning.message} ${warning.threshold}${unit}`
}

export function AnalysisQuality({ selected, busy, canQuality, mutate, token, qcGroups, onClose }: Props) {
  const pending = qcGroups.filter(qcGroupBlocksPublishing)
  const [heldGroupId, setHeldGroupId] = useState<number | null>(() => {
    // 自动弹窗只走待处理组。手动重开时优先定位有剔除记录的组。
    if (pending.length) return null
    const reviewed = qcGroups.find(item => item.members.some(member => !member.included)) ?? qcGroups.find(qcGroupReviewed)
    return reviewed ? groupId(reviewed) : null
  })
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const [error, setError] = useState('')
  // 剔除后即使已达标，也保留当前组供恢复或确认。
  const group = qcGroups.find(item => groupId(item) === heldGroupId) ?? pending[0]
  useEffect(() => {
    if (!group && !busy) onClose()
  }, [busy, group, onClose])
  if (!group) return null

  const snapshot = selected.quality.latest_snapshot
  const writable = canQuality && !busy && selected.status === 'completed' && !!snapshot
  const blocked = qcGroupBlocksPublishing(group)
  const stats = group.statistics
  const reviewable = qcGroups.filter(item => item === group || qcGroupBlocksPublishing(item) || qcGroupReviewed(item))
  const current = group.members.find(member => member.line_result_id === selectedId)
    ?? group.members.find(needsReview) ?? group.members.find(member => !member.included) ?? group.members[0]
  const canAccept = writable && stats.effective_count > 0 && !qcHasInvalidMeasurement(group)
  const canExclude = (member: AnalysisQcMember) =>
    member.included && stats.effective_count > (invalidReason(member) || needsReview(member) ? 0 : 1)
  const reportError = (failure: unknown) =>
    setError(failure instanceof Error ? failure.message : '数据检查失败，请重新统计')

  const save = async (action: keyof typeof reasons | 'recalculate', member?: AnalysisQcMember) => {
    if (!writable || !snapshot) return
    if (action === 'accept' && (!blocked || !canAccept)) return
    if (action === 'confirmPeak' && (!member || !needsReview(member))) return
    if (action === 'exclude' && (!member || !canExclude(member))) return
    if (action === 'restore' && (!member || member.included)) return
    setError('')
    if (action !== 'accept' && action !== 'confirmPeak') setHeldGroupId(groupId(group))
    const saved = await mutate(() => action === 'recalculate'
      ? api.recalculateAnalysisQuality(token, selected.id)
      : api.decideAnalysisQuality(token, selected.id, {
          acquisition_task_id: group.acquisition_task_id,
          sample_group_position: group.sample_group_position,
          qc_snapshot_id: action === 'accept' || action === 'confirmPeak' ? snapshot.id : undefined,
          line_id: group.line_id,
          action: action === 'confirmPeak' ? 'accept' : action,
          confirm_peak_fallback: action === 'confirmPeak' || undefined,
          line_result_id: member?.line_result_id ?? null,
          reason: reasons[action],
        }), '', undefined, reportError)
    if (saved && (action === 'accept' || action === 'confirmPeak')) {
      setSelectedId(null)
      setHeldGroupId(null)
    }
  }

  return (
    <ViewerDialog title="数据检查" onClose={onClose} closeDisabled={busy}>
      <div className="analysis-quality-dialog" aria-busy={busy}>
        <div className="quality-identifiers" aria-live="polite">
          <span>谱线 <strong>{group.element} {group.wavelength_nm.toFixed(4)} nm</strong></span>
          {reviewable.length > 1 ? <label>分析号 <select aria-label="复核分析号" disabled={busy} value={groupId(group)}
            onChange={event => { setHeldGroupId(Number(event.target.value)); setSelectedId(null); setError('') }}>
            {reviewable.map(item => <option key={groupId(item)} value={groupId(item)}>
              {groupSampleLabel(selected)(item)}{qcGroupBlocksPublishing(item) ? '（待处理）'
                : item.members.some(member => !member.included) ? '（已剔除重复）' : '（已处理）'}
            </option>)}
          </select></label> : <span>分析号 <strong>{groupSampleLabel(selected)(group)}</strong></span>}
          <span>待处理 {pending.length} 组</span>
        </div>
        <div className="quality-details">
          <div className="quality-repeats" key={groupId(group)}>
            <table aria-label={`${group.sample_name}重复测量明细`}>
              <thead><tr><th>序号</th><th>强度</th><th>状态</th></tr></thead>
              <tbody>
                {group.members.map(member => {
                  const chosen = member === current
                  const invalid = invalidReason(member)
                  return (
                    <tr key={member.line_result_id} tabIndex={chosen ? 0 : -1} aria-selected={chosen}
                      className={!member.included ? 'excluded' : invalid ? 'invalid' : ''}
                      onFocus={() => setSelectedId(member.line_result_id)}
                      onClick={event => event.currentTarget.focus()}
                      onDoubleClick={() => void save(member.included ? 'exclude' : 'restore', member)}
                      onKeyDown={event => {
                        if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return
                        event.preventDefault()
                        const row = event.currentTarget
                        const next = event.key === 'ArrowDown' ? row.nextElementSibling : row.previousElementSibling
                        if (next instanceof HTMLTableRowElement) next.focus()
                      }}>
                      <td>{member.repeat_index + 1}</td>
                      <td>{invalid
                        ? <span title="无有效定量强度，请在测量结果中复核原始峰值">—</span>
                        : <span className={member.included && member.peak_fallback ? 'review-value' : undefined}
                            title={member.peak_fallback || String(member.value)}>{reading(member.value, 6)}</span>}</td>
                      <td>{!member.included ? '已剔除' : invalid ?? (member.peak_fallback
                        ? <span className={member.peak_confirmed ? undefined : 'review-value'} title={member.peak_fallback}>
                            {member.peak_confirmed ? '已确认' : '待复核'}
                          </span> : '有效')}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
          <dl aria-label="重复测量统计">
            <dt>平均值</dt><dd>{reading(stats.mean)}</dd>
            <dt>最小值</dt><dd>{reading(stats.minimum)}</dd>
            <dt>最大值</dt><dd>{reading(stats.maximum)}</dd>
            <dt>极差</dt><dd>{reading(stats.range)}</dd>
            <dt>标准偏差</dt><dd>{reading(stats.stddev)}</dd>
            <dt>RSD（%）</dt><dd>{reading(stats.rsd, 2)}</dd>
            <dt>ID</dt><dd>{reading(stats.id, 2)}</dd>
            <dt>有效点数</dt><dd>{stats.effective_count}</dd>
          </dl>
        </div>
        <div role="note" aria-label="重复测量提示" className={blocked ? 'quality-warning' : 'quality-ready'}>
          {blocked ? group.warnings.map(warningText).join('，') || '本组无有效重复，请恢复或重新测量'
            : group.warning_accepted && group.warnings.length ? `已接受提示　${group.warnings.map(warningText).join('，')}` : '本组检查通过'}
        </div>
        {qcHasInvalidMeasurement(group) && !group.members.some(needsReview) &&
          <p>本线暂不能拟合。关闭后可切换至其他谱线继续复核，合并结果前须处理所有异常。</p>}
        {!canQuality && <p role="note">当前账户只能查看，请由有重复质控权限的人员处理。</p>}
        {error && <p role="alert">{error}</p>}
        <footer>
          <button type="button" className="secondary-button" disabled={!writable}
            onClick={() => void save('recalculate')}>重新统计</button>
          <button type="button" className="secondary-button" accessKey="y" disabled={!writable || !current || current.included}
            onClick={() => void save('restore', current)}>恢复</button>
          <button type="button" className="secondary-button" accessKey="n" disabled={!writable || !current || !canExclude(current)}
            onClick={() => void save('exclude', current)}>剔除</button>
          {current && needsReview(current) ?
            <button type="button" className="primary-button" disabled={!writable}
              onClick={event => { if (event.detail <= 1) void save('confirmPeak', current) }}>确认采用参考值</button>
          : <button type="button" className="primary-button" accessKey="o" disabled={busy || (blocked && !canAccept)}
            onClick={event => {
              if (event.detail > 1) return
              if (blocked) void save('accept')
              else setHeldGroupId(null)
            }}>{blocked ? '接受提示' : '确定'}</button>}
        </footer>
      </div>
    </ViewerDialog>
  )
}
