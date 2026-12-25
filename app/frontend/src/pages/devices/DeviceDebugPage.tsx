import { useCallback, useEffect, useRef, useState } from 'react'
import type { Settings, DeviceProfile } from '../../api'
import { PageHeading } from '../../components/PageHeading'
import { AcquisitionPage } from './AcquisitionPage'
import { SoftwareParameters } from './SoftwareParameters'
import { DataLocationForm } from './DataLocationForm'
import { DeviceParameters } from './DeviceParameters'
import { hardwareLockStore } from '../../stores/hardwareLockStore'

type Tab = 'device' | 'alignment'
type Props = {
  token: string
  permissions: string[]
  settings: Settings | null
  initialView: string | null
  onSettingsChange: (settings: Settings) => void
  onViewChange: (view: Tab) => void
  onToast: (message: string) => void
}

export function DeviceDebugPage({ token, permissions, settings, initialView, onSettingsChange, onViewChange, onToast }: Props) {
  const readDevices = permissions.includes('devices.read')
  const readSoftware = permissions.includes('settings.read')
  const tabs: Array<{ id: Tab; label: string; allowed: boolean }> = [
    { id: 'device', label: '软件设置', allowed: readDevices || readSoftware },
    { id: 'alignment', label: '调试对中', allowed: readDevices }
  ]
  const first: Tab = readDevices && (initialView === 'mercury' || initialView === 'alignment') ? 'alignment' : 'device'
  const [tab, setTab] = useState<Tab>(first)
  const [visited, setVisited] = useState<Set<Tab>>(() => new Set([first]))
  const [actionsTarget, setActionsTarget] = useState<HTMLDivElement | null>(null)
  const [revision, setRevision] = useState(0)
  const [profile, setProfile] = useState<DeviceProfile | null>(null)
  const onDeviceSaved = useCallback(() => setRevision(value => value + 1), [])
  const latestSettings = useRef(settings)
  useEffect(() => { latestSettings.current = settings }, [settings])
  const applySettings = (saved: Settings, section: 'display' | 'analysis') => {
    const merged = { ...(latestSettings.current ?? saved), [section]: saved[section] }
    latestSettings.current = merged
    onSettingsChange(merged)
  }
  useEffect(() => {
    setTab(first)
    setVisited(current => current.has(first) ? current : new Set([...current, first]))
  }, [first])
  const choose = (next: Tab) => {
    if (next === tab) return
    const blocked = hardwareLockStore.blockedReason()
    if (blocked && !(next === 'device' && hardwareLockStore.canHandOffDeviceRecovery())) {
      onToast(blocked)
      return
    }
    setTab(next)
    setVisited(current => new Set([...current, next]))
    onViewChange(next)
  }
  const navigation = <nav className="page-heading-switcher" role="tablist" aria-label="软件设置功能">
    {tabs.filter(item => item.allowed).map(item => <button key={item.id} type="button" role="tab"
      id={`device-tab-${item.id}`} aria-controls={`device-panel-${item.id}`} aria-selected={tab === item.id}
      onClick={() => choose(item.id)}>{item.label}</button>)}
  </nav>
  return <>
    <PageHeading title="软件设置" icon="devices" navigation={navigation} actionsRef={setActionsTarget} />
    <div className="page-content device-debug-page refined-page remaining-page" data-testid="device-debug-page">
      {tabs.filter(item => item.allowed && visited.has(item.id)).map(item => <div className="device-debug-panel" key={item.id}
        id={`device-panel-${item.id}`} role="tabpanel" aria-labelledby={`device-tab-${item.id}`} hidden={tab !== item.id}>
        {item.id === 'device' && <div className="device-settings-sections">
          {readDevices && <DeviceParameters selectedId={profile?.id ?? null} token={token} canWrite={permissions.includes('devices.write')} canExecute={permissions.includes('devices.execute')}
              handoffPurpose={permissions.includes('acquisition.execute') ? 'acquisition'
                : permissions.includes('dispersion.execute') ? 'dispersion' : undefined}
              canWriteScreen={permissions.includes('settings.write')} settings={settings} onSettingsChange={saved => applySettings(saved, 'display')}
              revision={revision} onSaved={onDeviceSaved} onProfileChange={setProfile} onToast={onToast} active={tab === item.id} />}
          {readSoftware && settings && <SoftwareParameters token={token} settings={settings} canWrite={permissions.includes('settings.write')}
            onSettingsChange={saved => applySettings(saved, 'analysis')} onToast={onToast} />}
          {readSoftware && <DataLocationForm key={token} token={token} canWrite={permissions.includes('settings.write')} onToast={onToast} />}
        </div>}
        {item.id === 'alignment' && <AcquisitionPage token={token}
          canExecute={permissions.includes('devices.execute')} preferredProfileId={profile?.id} revision={revision} actionsTarget={actionsTarget}
          active={tab === item.id} onToast={onToast} />}
      </div>)}
    </div>
  </>
}
