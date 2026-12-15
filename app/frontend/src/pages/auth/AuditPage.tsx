import { SectionHeading } from '../../components/SectionHeading'
import { useCallback, useEffect, useState } from 'react'
import { AlertTriangle, RefreshCw } from 'lucide-react'
import { api, type AuditEvent } from '../../api'
import { formatTime } from '../../components/dateFormat'

const actions: Record<string, string> = {
  bootstrap: '初始化管理员', login: '登录', 'user.create': '创建用户', 'user.permission.change': '调整用户权限',
  'role.permission.change': '调整角色权限', 'role.permission.migrate': '迁移角色权限',
  'settings.update': '修改设置', 'settings.reset': '重置设置', 'runtime_event.create': '记录运行消息',
  'runtime_event.clear': '清除运行记录', 'about.view': '查看软件信息', 'activation.install': '安装授权',
  'support.open': '开启远程诊断', 'support.refresh': '刷新远程诊断', 'support.close': '关闭远程诊断',
  'method.create': '新建方法', 'method.rename': '重命名方法', 'method.metadata.update': '修改方法信息',
  'method.update': '修改方法', 'method.publish': '保存方法版本', 'method.daily_calibration.save': '保存日常校线',
  'method.legacy_semantics.upgrade': '升级旧方法参数', 'method.pause': '停用方法', 'method.resume': '启用方法',
  'method.delete': '删除方法', 'method.copy': '复制方法', 'method.open': '打开方法',
  'method.print.settings': '修改方法打印设置', 'method.preview': '预览方法', 'method.pdf.export': '导出方法 PDF',
  'method.text.export': '导出方法文本', 'method.print': '打印方法',
  'spectral_line.create': '添加谱线', 'spectral_line.update': '修改谱线', 'spectral_line.toggle': '切换谱线启用状态',
  'spectral_line.delete': '删除谱线', 'spectral_line.reorder': '调整谱线顺序',
  'legacy_migration.stage': '暂存旧方法', 'legacy_migration.commit': '提交旧方法迁移',
  'legacy_migration.preferences.apply': '应用旧版设置', 'spectrum_migration.stage': '暂存谱图',
  'spectrum_migration.commit': '提交谱图迁移', 'result_migration.stage': '暂存分析结果',
  'result_migration.commit': '提交结果迁移', 'sample_queue.create': '创建队列', 'sample_queue.select': '选择队列',
  'sample_queue.update': '修改队列', 'sample_queue.rename': '重命名队列', 'sample_queue.sam_import': '导入 SAM',
  'sample_queue.sam_export': '导出 SAM', 'sample_queue.xlsx_import': '导入 Excel 样号', 'sample_queue.xlsx_export': '导出 Excel 样号',
  'spectrum.view': '查看谱图', 'spectrum.export': '导出谱图', 'spectrum.print': '打印谱图', 'spectrum.sample_numbers.save': '保存谱图样号',
  'device_profile.create': '创建设备配置', 'device.profile.select': '选择设备配置', 'device.bluetooth.hide': '隐藏蓝牙设备',
  'device_profile.update': '修改设备配置', 'device.connect': '连接设备', 'device.connect.failed': '设备连接失败',
  'device.connection_test': '测试连接', 'device.connection_test.failed': '连接测试失败',
  'device.connection_test.retry_stop': '重试停止连接测试', 'device.connection_test.retry_stop.failed': '重试停止连接测试失败',
  'device.connection_test.operator_confirmed_stop': '人工确认连接测试已停止', 'device.disconnect': '断开设备',
  'device.debug.start': '开始调试对中', 'device.debug.turn': '调试切角', 'device.debug.failed': '调试失败',
  'device.debug.step': '单步调试', 'device.debug.stop': '停止调试', 'device.debug.fault': '调试故障',
  'dispersion.task.create': '新建色散任务', 'dispersion.task.discard': '删除色散任务', 'dispersion.task.start': '开始色散摄谱',
  'dispersion.task.pause': '暂停色散摄谱', 'dispersion.task.resume': '继续色散摄谱', 'dispersion.task.stop.request': '请求停止色散摄谱',
  'dispersion.task.stop': '停止色散摄谱', 'dispersion.task.failed': '色散摄谱失败', 'dispersion.frame.capture': '采集色散帧',
  'dispersion.observation.print': '打印色散读数', 'dispersion.observation.copy': '复制色散读数',
  'dispersion.line.create': '新增色散谱线', 'dispersion.line.update': '修改色散谱线', 'dispersion.gap.update': '修改 CCD 间距',
  'dispersion.line.delete': '删除色散谱线', 'dispersion.line.locate': '定位色散谱线', 'dispersion.line.move': '移动色散谱线',
  'dispersion.line.position.save': '保存谱线位置', 'dispersion.line.position.restore': '恢复谱线位置',
  'dispersion.calibration.fit': '拟合色散曲线', 'dispersion.calibration.publish': '发布色散曲线',
  'dispersion.calibration.bind': '绑定色散曲线', 'dispersion.calibration.rename': '重命名色散曲线',
  'dispersion.calibration.archive': '归档色散曲线', 'dispersion.calibration.restore': '恢复色散曲线',
  'dispersion.calibration.delete': '删除色散曲线', 'acquisition.task.create': '创建采集任务',
  'acquisition.task.start_blocked': '采集启动受阻', 'acquisition.task.discard': '删除采集任务',
  'acquisition.task.start': '开始摄谱', 'acquisition.task.pause': '暂停摄谱', 'acquisition.task.resume': '继续摄谱',
  'acquisition.task.stop': '停止摄谱', 'acquisition.task.failed': '采集失败', 'acquisition.frame.capture': '采集帧',
  'acquisition.task.completed': '完成采集', 'acquisition.repeat.start': '开始重复采集', 'acquisition.interval.mark': '标记曝光区间',
  'acquisition.sample.rename': '修改样号', 'acquisition.sample.discard': '删除采集样品', 'acquisition.turn.position': '转角定位',
  'acquisition.anomaly.detected': '发现采集异常', 'acquisition.decision.correct': '修正采集异常',
  'acquisition.decision.retry': '重试采集', 'acquisition.decision.manual': '人工处理采集异常',
  'acquisition.decision.accept': '接受采集结果', 'acquisition.decision.stop': '异常停止', 'acquisition.task.safety_stop': '安全停机',
  'hardware.sample.save': '保存硬件样品', 'analysis.legacy.import': '导入旧分析数据', 'analysis.run.create': '新建分析批次',
  'analysis.run.start': '开始分析', 'analysis.run.cancel': '取消分析', 'analysis.run.failed': '分析失败',
  'analysis.intervention.accept': '接受干预结果', 'analysis.intervention.discard': '舍弃干预结果',
  'analysis.qc.recalculate': '重新统计重复性', 'analysis.qc.accept': '接受重复测量', 'analysis.qc.exclude': '剔除重复测量',
  'analysis.qc.restore': '恢复重复测量', 'analysis.curve.set_fit': '设置拟合方式', 'analysis.curve.set_coordinate': '设置曲线坐标',
  'analysis.curve.set_active': '调整参与拟合状态', 'analysis.curve.adjust': '修正标准点', 'analysis.curve.adapt_control': '适配管理样',
  'analysis.curve.restore': '恢复标准点', 'analysis.curve.restore_all': '恢复全部标准点', 'analysis.curve.fit': '拟合标准曲线',
  'analysis.curve.publish': '确认标准曲线', 'analysis.time_series.export': '导出分时数据', 'analysis.results.merge': '合并分析结果',
  'analysis.curve.preview': '预览曲线', 'analysis.curve.print': '打印曲线', 'analysis.observation.print': '打印分析读数',
  'analysis.observation.export': '导出分析读数', 'analysis.sample_numbers.xlsx_export': '导出分析样号', 'analysis.intensity.output': '输出分析强度',
  'postprocessing.interval.view': '查看区间', 'postprocessing.interval.export': '导出区间', 'postprocessing.edt.convert': '转换蒸发谱图',
  'postprocessing.recalculate': '重新计算', 'postprocessing.recalculate.retained': '保留重算结果', 'postprocessing.export': '导出数据',
  'postprocessing.intensity.output': '输出强度数据', 'postprocessing.full_time.export': '导出全时数据',
  'postprocessing.prepared.import': '导入处理前数据', 'postprocessing.prepared.dispersion': '保存处理前色散数据',
  'report.create': '建立报告', 'report.preview': '预览报告', 'report.confirm': '确认报告', 'report.export': '导出报告',
  'maintenance.backup': '备份数据', 'maintenance.verify': '验证备份', 'maintenance.restore.rehearsal': '演练恢复',
  'maintenance.checkpoint': '写入数据库检查点', 'maintenance.optimize': '优化数据库', 'maintenance.reclaim': '回收空间',
  'maintenance.retention': '更新保留设置', 'maintenance.logs': '管理日志', 'maintenance.temp': '清理临时文件', 'help.view': '查看帮助',
}

const targets: Record<string, string> = {
  method: '方法', method_version: '方法版本', analysis_run: '分析批次', acquisition_task: '采集任务',
  dispersion_task: '色散任务', device_profile: '设备配置', sample_queue: '样品队列', spectrum: '谱图',
  user: '用户', role: '角色', report: '报告', device: '设备', session: '会话', settings: '设置',
  database: '数据库', system: '系统', runtime_event: '运行消息', legacy_migration_run: '方法迁移',
  result_migration_run: '结果迁移', spectrum_migration_run: '谱图迁移',
}

function auditTarget(event: AuditEvent) {
  const parts = [targets[event.target_type] ?? '记录']
  if (event.target_id != null && !/^(?:[a-f0-9]{32,}|[a-f0-9-]{36})$/i.test(String(event.target_id))) {
    parts.push(String(event.target_id))
  }
  try {
    const version = JSON.parse(event.details_json)?.version
    if (Number.isInteger(version)) parts.push(`· 版本 ${version}`)
  } catch { /* Older events can contain plain text. */ }
  return parts.join(' ')
}


export function AuditPage({ token }: { token: string }) {
  const [events, setEvents] = useState<AuditEvent[]>([])
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const load = useCallback(async () => {
    setLoading(true)
    try {
      setEvents(await api.audit(token))
      setError(null)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '无法读取审计记录')
    } finally {
      setLoading(false)
    }
  }, [token])
  useEffect(() => {
    void load()
  }, [load])
  return (
    <div className="page-content auth-page refined-page remaining-page">
      
      <section className="surface auth-section audit-section">
        <div className="surface-heading">
          <SectionHeading title={<>变更记录  <span className="count-badge">{events.length}</span> </>} />
          <div className="file-actions"> <button type="button" className="secondary-button" onClick={() => void load()} disabled={loading}>
          <RefreshCw size={16} className={loading ? 'spin' : ''} />
          {loading ? '刷新中…' : '刷新'}
        </button> </div>
        </div>
        {error ? (
          <div className="auth-error">
            <AlertTriangle size={15} />
            {error}
          </div>
        ) : (
          <div className="auth-table-wrap">
            <table className="auth-table audit-table">
              <thead>
                <tr>
                  <th>时间</th>
                  <th>操作者</th>
                  <th>动作</th>
                  <th>目标</th>
                </tr>
              </thead>
              <tbody>
                {events.map((event) => (
                  <tr key={event.id}>
                    <td>{formatTime(event.created_at)}</td>
                    <td>{event.actor_user_id == null ? '系统' : `用户 ${event.actor_user_id}`}</td>
                    <td><strong>{actions[event.action] ?? '其他操作'}</strong></td>
                    <td>{auditTarget(event)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  )
}
