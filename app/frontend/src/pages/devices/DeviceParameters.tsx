import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { RefreshCw, Save } from 'lucide-react'
import { api, type DevicePort, type DeviceProfile, type Settings } from '../../api'
import { ConnectionPortSelect, connectionValue } from './ConnectionPortSelect'
import { NumericInput, reportInvalidNumericInput } from '../../components/NumericInput'
import { FormFeedback, useFormFeedback } from '../../components/FormFeedback'
import { SectionHeading } from '../../components/SectionHeading'
import { useConfirmation } from '../../components/ActionConfirmation'
import { screenPixelWidth } from '../../components/screenCalibration'
import { advanceParameterField } from './parameterFormKeyboard'
import { acquireHardwareOperation, hardwareLockStore, useHardwareLock, useHardwareOwner } from '../../stores/hardwareLockStore'
import { DeviceStopRecovery } from './DeviceStopRecovery'

const owner = 'device-parameters'
const defaultDriftUm = 300

function normalizeDrift(text: string): number {
  const value = Number(text.trim())
  return /^\d+$/.test(text.trim()) && value >= 200 && value <= 500 ? value : defaultDriftUm
}

export function DeviceParameters({ selectedId, token, canWrite, canExecute, canWriteScreen, settings, onSettingsChange, onSaved, onProfileChange, onToast, active = true, revision = 0, handoffPurpose }: {
  selectedId: number | null; token: string; canWrite: boolean; canExecute: boolean; canWriteScreen: boolean
  settings: Settings | null; onSettingsChange: (settings: Settings) => void
  onSaved: () => void; onToast: (message: string) => void; active?: boolean
  onProfileChange: (profile: DeviceProfile | null) => void
  revision?: number
  handoffPurpose?: 'acquisition' | 'dispersion'
}) {
  useHardwareOwner(token, owner, active)
  const [profiles, setProfiles] = useState<DeviceProfile[]>([])
  const [ports, setPorts] = useState<DevicePort[]>([])
  const [draft, setDraft] = useState<DeviceProfile | null>(null)
  const [currentProfileId, setCurrentProfileId] = useState<number | null>(null)
  const [slots, setSlots] = useState('')
  const [drift, setDrift] = useState(String(defaultDriftUm))
  const [serviceMode, setServiceMode] = useState(false)
  const [screenWidth, setScreenWidth] = useState(settings?.display.screen_width_mm ?? 409.2)
  const [saving, setBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const { operation, status } = useHardwareLock()
  const stopUnconfirmed = status === 'stop_unconfirmed'
  const busy = saving || loading || selectedId !== currentProfileId || operation?.owner === 'device-connection'
  const loadGeneration = useRef(0)
  const [testMessage, setTestMessage] = useState('')
  const feedback = useFormFeedback()
  const confirm = useConfirmation()
  const inFlight = useRef(false)
  const dirty = useRef(false)
  const screenDirty = useRef(false)
  const form = useRef<HTMLFormElement>(null)
  const formId = useId()
  const lastSerialPort = useRef<string>('')
  const lastSerialProfileId = useRef<number | null>(null)
  const select = (profile: DeviceProfile) => {
    feedback.clear()
    dirty.current = false
    setTestMessage('')
    setDraft(profile)
    setSlots(profile.ccd_indices.map(index => index + 1).join(', '))
    setDrift(String(profile.allow_ccd_drift_um ?? defaultDriftUm))
  }
  const choosePort = async (value: string, restorePrevious = false) => {
    if (!canWrite || busy || inFlight.current) return
    if (!value) return
    if (dirty.current || screenDirty.current) return onToast('请先保存当前设备参数，再切换通讯口')
    const operation = acquireHardwareOperation({ owner, kind: 'save' }, onToast)
    if (!operation) return
    inFlight.current = true; setBusy(true)
    try {
      const previous = restorePrevious ? profiles.find(item => item.id === lastSerialProfileId.current && item.enabled && item.transport === 'serial' && connectionValue(item) === value) : null
      const current = previous ? await api.selectDeviceProfile(token, previous.id)
        : await api.selectDevicePort(token, value === 'simulator' ? 'simulator' : 'serial', value === 'simulator' ? undefined : Number(value.slice(3)))
      if (!hardwareLockStore.owns(operation)) return
      if (current.transport === 'serial') { lastSerialPort.current = connectionValue(current); lastSerialProfileId.current = current.id }
      const next = await api.deviceProfiles(token)
      if (!hardwareLockStore.owns(operation)) return
      setProfiles(next); setCurrentProfileId(current.id); setServiceMode(false); select(current); onProfileChange(current); onSaved()
    }
    catch (error) {
      hardwareLockStore.failOperation(operation, error)
      onToast(error instanceof Error ? error.message : '选择设备失败')
    }
    finally { hardwareLockStore.completeOperation(operation); inFlight.current = false; setBusy(false) }
  }
  const load = useCallback(async () => {
    const request = ++loadGeneration.current
    setLoading(true)
    try {
      const [next, current, available] = await Promise.all([api.deviceProfiles(token), api.currentDeviceProfile(token), api.devicePorts(token).catch(() => [])])
      if (request !== loadGeneration.current) return
      setPorts(available); setProfiles(next); setCurrentProfileId(current?.id ?? null); onProfileChange(current)
      const profile = next.find(item => item.id === current?.id) ?? next[0]
      if (profile && !dirty.current && !screenDirty.current) select(profile)
      if (current?.transport === 'serial') { lastSerialPort.current = connectionValue(current); lastSerialProfileId.current = current.id }
      else if (!lastSerialPort.current) { const serial = next.find(item => item.enabled && item.transport === 'serial'); lastSerialPort.current = serial ? connectionValue(serial) : available[0]?.device ?? ''; lastSerialProfileId.current = serial?.id ?? null }
    }
    catch (error) { if (request === loadGeneration.current) onToast(error instanceof Error ? error.message : '读取设备参数失败') }
    finally { if (request === loadGeneration.current) setLoading(false) }
  }, [token, onToast, onProfileChange])
  useEffect(() => {
    void load()
    return () => { loadGeneration.current++ }
  }, [load, revision])
  useEffect(() => {
    if (!screenDirty.current) setScreenWidth(settings?.display.screen_width_mm ?? 409.2)
  }, [settings])
  useEffect(() => {
    if (!active || !canWrite) return
    const unlock = (event: KeyboardEvent) => {
      if (event.ctrlKey && event.altKey && event.key.toLowerCase() === 'w') {
        event.preventDefault()
        setServiceMode(true)
      }
    }
    window.addEventListener('keydown', unlock)
    return () => window.removeEventListener('keydown', unlock)
  }, [active, canWrite])
  const screenPixels = screenPixelWidth(settings?.display.screen_resolution_px || 1920)
  const indices = slots.trim().split(/[,，\s]+/).map(value => Number(value) - 1)
  const original = profiles.find(item => item.id === draft?.id)
  const connectionChanged = !draft || !original || draft.baud_rate !== original.baud_rate
    || indices.length !== original.ccd_indices.length || indices.some((index, i) => index !== original.ccd_indices[i])
    || serviceMode && normalizeDrift(drift) !== (original.allow_ccd_drift_um ?? defaultDriftUm)
  const save = async () => {
    if (!draft || !canWrite || busy || inFlight.current) return
    if (!currentProfileId) return feedback.show('请选择通讯口，或启用模拟设备', ['port'])
    if (draft.id !== currentProfileId) return feedback.show('通讯口已切换，请重新读取当前设备参数', ['port'])
    if (form.current?.querySelector('[data-numeric-input]:invalid:not(:disabled)')) {
      requestAnimationFrame(() => reportInvalidNumericInput(form.current))
      return
    }
    const volume = draft.frame_count * draft.ccds_per_frame
    if (!slots.trim() || indices.some(index => !Number.isInteger(index) || index < 0 || index >= volume) || new Set(indices).size !== indices.length)
      return feedback.show(`安装插槽须为 1–${volume} 之间不重复的整数`, ['ccd_indices'])
    const operation = acquireHardwareOperation({ owner, kind: 'save', profileId: draft.id }, onToast)
    if (!operation) return
    feedback.clear()
    inFlight.current = true; setBusy(true)
    try {
      const saveScreen = canWriteScreen && screenDirty.current
      const screenOnly = saveScreen && !connectionChanged
      const saved = await api.updateDeviceProfile(token, draft.id, {
        ...(!screenOnly ? { baud_rate: draft.baud_rate, ccd_indices: indices } : {}),
        ...(!screenOnly && serviceMode ? { allow_ccd_drift_um: normalizeDrift(drift) } : {}),
        ...(saveScreen ? { screen_width_mm: screenWidth, screen_resolution_px: Math.min(16000, screenPixels) } : {}) })
      if (!hardwareLockStore.owns(operation)) return
      setCurrentProfileId(saved.id)
      setProfiles(current => current.map(item => item.id === saved.id ? saved : item))
      if (saveScreen) {
        try {
          const current = await api.settings(token)
          if (!hardwareLockStore.owns(operation)) return
          const savedSettings = await api.saveSettings(token, { display: { ...current.display,
            screen_width_mm: screenWidth, screen_resolution_px: Math.min(16000, screenPixels) } })
          if (!hardwareLockStore.owns(operation)) return
          screenDirty.current = false; onSettingsChange(savedSettings)
        } catch (error) {
          onSaved()
          throw new Error(`设备档案已更新，屏幕参数保存失败，请重试：${error instanceof Error ? error.message : '未知错误'}`)
        }
      }
      select(saved); onProfileChange(saved)
      onSaved(); onToast(screenOnly ? '屏幕参数已保存' : '设备参数已保存，重新连接设备后使用新参数')
    } catch (error) {
      hardwareLockStore.failOperation(operation, error)
      feedback.report(error, '保存设备参数失败')
    }
    finally { hardwareLockStore.completeOperation(operation); inFlight.current = false; setBusy(false) }
  }
  const testConnection = async () => {
    if (!draft || !canExecute || busy || draft.id !== currentProfileId || inFlight.current) return
    if (connectionChanged) return onToast('请先保存设备参数，再进行连接测试')
    const handoff = hardwareLockStore.getSnapshot().status === 'connected_idle' ? handoffPurpose : undefined
    const operation = acquireHardwareOperation({ owner, kind: 'test', profileId: draft.id }, onToast)
    if (!operation) return
    inFlight.current = true; setBusy(true)
    setTestMessage(draft.transport === 'serial' ? '正在执行一次短采集，等待有效CCD响应…' : '正在测试模拟设备…')
    try {
      const result = await api.testDeviceConnection(token, draft.id, handoff)
      if (!result.passed) throw new Error('连接测试未通过')
      if (result.connected) throw new Error('连接测试结束后串口状态仍需核实')
      if (!hardwareLockStore.completeOperation(operation, { portReleased: Boolean(handoff) })) return
      const message = draft.transport === 'serial' ? '连接测试通过：已收到有效CCD数据，测试结束后串口已关闭' : '模拟设备连接测试通过'
      setTestMessage(message); onToast(message)
    } catch (error) {
      hardwareLockStore.failOperation(operation, error)
      setTestMessage('')
      void confirm({ title: '连接测试失败', message: error instanceof Error ? error.message : '未能连接设备',
        confirmLabel: '确定', cancelLabel: null })
    }
    finally { inFlight.current = false; setBusy(false) }
  }
  if (!draft && loading) return <section className="surface device-parameter-form" role="status">正在读取设备参数…</section>
  if (!draft) return <section className="surface device-parameter-form"><p>暂无设备档案</p><button className="secondary-button" onClick={() => void load()}><RefreshCw size={15} />重新读取</button></section>
  return <form id={formId} ref={form} noValidate aria-label="设备参数" className="device-parameter-form device-parameter-cards"
    onChangeCapture={feedback.clear} onKeyDownCapture={advanceParameterField} onSubmit={event => { event.preventDefault(); void save() }}>
    <div className="surface device-parameter-card legacy-device-parameters">
      <header className="device-parameter-header">
        <SectionHeading title="设备参数" />
        <div className="connection-actions device-save-actions">
          <button type="button" className="secondary-button" disabled={busy} onClick={() => {
            const saved = profiles.find(item => item.id === draft.id); if (saved) select(saved)
            screenDirty.current = false; setScreenWidth(settings?.display.screen_width_mm ?? 409.2)
          }}>还原参数</button>
          <button type="submit" form={formId} className="primary-button" disabled={!canWrite || busy}><Save size={15} />保存设备参数</button>
        </div>
      </header>
      <FormFeedback feedback={feedback} />
      <div className="device-parameter-columns">
        <section className="legacy-computer-parameters" aria-label="电脑设置">
          <fieldset className="legacy-parameter-group" disabled={busy}>
            <legend>通讯参数</legend>
            <div {...feedback.field('port', 'transport')} className="legacy-communication-row">
              <ConnectionPortSelect value={currentProfileId ? draft.transport === 'serial' ? connectionValue(draft) : lastSerialPort.current : ''} ports={ports}
                savedPorts={profiles.filter(item => item.transport === 'serial').map(item => item.port)} disabled={!canWrite || busy || draft.transport === 'simulator' && Boolean(currentProfileId)}
                onChange={value => void choosePort(value)} />
            </div>
            <div className="legacy-communication-row">
              <span className="communication-label">模式</span>
              <label className="checkbox-row"><input type="checkbox" checked={Boolean(currentProfileId && draft.transport === 'simulator')} disabled={!canWrite || busy}
                onChange={event => { if (!event.target.checked && !lastSerialPort.current) return onToast('请先刷新端口，选择真实设备的通讯口'); void choosePort(event.target.checked ? 'simulator' : lastSerialPort.current, !event.target.checked) }} />模拟设备（用于测试）</label>
            </div>
            <div className="legacy-communication-row legacy-communication-test">
              <span className="communication-label">操作</span>
              {draft.transport === 'serial' && <label className="field legacy-parameter-row"><span>波特率</span><select {...feedback.field('baud_rate')} disabled={!canWrite} value={draft.baud_rate} onChange={event => { dirty.current = true; setDraft({ ...draft, baud_rate: Number(event.target.value) }) }}>
                {Array.from(new Set([draft.baud_rate, 460800, 921600])).sort((a, b) => a - b).map(value => <option key={value} value={value}>{value}</option>)}
              </select></label>}
              <button type="button" className="secondary-button" onClick={() => void api.devicePorts(token).then(available => { if (!lastSerialPort.current) lastSerialPort.current = available[0]?.device ?? ''; setPorts(available) }).catch(error => onToast(error.message))}>刷新端口</button>
              <button type="button" className="secondary-button" disabled={!canExecute || !currentProfileId || stopUnconfirmed} onClick={() => void testConnection()}>连接测试</button>
            </div>
            <DeviceStopRecovery token={token} active={active} canExecute={canExecute} onToast={onToast} />
            {draft.transport === 'simulator' && currentProfileId && <p className="field-hint">当前使用模拟器，曲线为模拟数据，不连接真实仪器。</p>}
            {draft.transport === 'serial' && <p className="field-hint">连接测试会按旧版执行一次短采集；收到有效CCD数据后才通过。</p>}
            {testMessage && <p className="field-hint" role="status">{testMessage}</p>}
          </fieldset>
          <fieldset className="legacy-parameter-group device-screen-fields" disabled={!canWrite || !canWriteScreen || busy}>
            <legend>屏幕参数</legend>
            <label className="field legacy-parameter-row"><span>当前分辨率（μm/点）</span><input disabled value={(screenWidth * 1000 / screenPixels).toFixed(1)} /></label>
            <label className="field legacy-parameter-row"><span>屏幕宽度（cm）</span><NumericInput {...feedback.field('screen_width_mm', 'display.screen_width_mm')} min={25.4} max={122.76} step="any" value={Number((screenWidth / 10).toFixed(4))}
              onValueChange={value => { screenDirty.current = true; setScreenWidth(Number((value * 10).toPrecision(15))) }} /></label>
          </fieldset>
        </section>
        <section className="ccd-settings-card legacy-ccd-parameters" aria-label="CCD设置">
          <fieldset className="legacy-parameter-group ccd-hardware-group" aria-label="CCD硬件规格">
            <div className="ccd-group-heading">
              <h3>CCD硬件规格</h3>
              <label className="checkbox-row mirror-readout"><input type="checkbox" aria-label="镜像CCD" disabled checked={draft.mirror} />镜像CCD · {draft.mirror ? '开' : '关'}</label>
            </div>
            <div className="ccd-specifications">
              <label className="field legacy-parameter-row"><span>CCD容量</span><input disabled value={draft.frame_count * draft.ccds_per_frame} /></label>
              <label className="field legacy-parameter-row"><span>CCD点数</span><input disabled value={draft.points_per_ccd} /></label>
              <label className="field legacy-parameter-row"><span>CCD点宽（μm）</span><input disabled value={draft.point_width_um.toFixed(1)} /></label>
              <label className="field legacy-parameter-row"><span>尾首间隔（μm）</span><input disabled value={settings?.analysis?.dispersion_nominal_gap_um ?? '未读取'} /></label>
            </div>
          </fieldset>
          <fieldset className="legacy-parameter-group ccd-service-fields" disabled={!canWrite || busy} onChange={() => { dirty.current = true }}>
            <legend><span>维护参数</span><small className="service-mode-hint">（{!canWrite ? '只读' : serviceMode ? '服务模式已启用' : '服务模式可编辑'}）</small></legend>
            <label className="field legacy-parameter-row"><span>安装插槽</span><input {...feedback.field('ccd_indices')} required disabled={!serviceMode} value={slots} onChange={event => setSlots(event.target.value)} /></label>
            <label className="field legacy-parameter-row"><span>允许漂移（μm）</span><input {...feedback.field('allow_ccd_drift_um')} disabled={!serviceMode} inputMode="numeric" title="200–500 μm"
              value={drift} onChange={event => setDrift(event.target.value)} onBlur={() => setDrift(String(normalizeDrift(drift)))} /></label>
          </fieldset>
        </section>
      </div>
    </div>
  </form>
}
