import type { ReactElement } from 'react'
import { pageOnDemand } from './pageOnDemand'
import type { About, AnalysisRun, AuthUser, Capability, CurrentMethodState, Settings } from '../api'
import type { NavigationEntry, Page } from '../navigation'
import type { WorkbenchIdentity } from '../stores/workbenchStore'
import type { GuardNavigation, RegisterDirtyGuard } from './navigationGuard'
import { Workspace } from '../pages/workspace/WorkspacePage'
import type { MethodShortcutRequest } from '../pages/methods/methodShortcuts'
import type { ReportSource } from '../pages/reports/ReportBuilder'
import type { SpectroscopyMode } from '../pages/acquisition/spectroscopySession'
import { MaintenancePage } from '../pages/maintenance/MaintenancePage'
import { HelpPage } from '../pages/help/HelpPage'
import { AboutPage } from '../pages/about/AboutPage'
import type { Updates } from '../platform/updates'
import { UsersPage } from '../pages/auth/UsersPage'

const MethodsPage = pageOnDemand(() => import('../pages/methods/MethodsPage').then(m => m.MethodsPage))
const MigrationWorkspace = pageOnDemand(() => import('../pages/migration/MigrationWorkspace').then(m => m.MigrationWorkspace))
const SpectrumViewerPage = pageOnDemand(() => import('../pages/spectra/SpectrumViewerPage').then(m => m.SpectrumViewerPage))
const PreparedImportPage = pageOnDemand(() => import('../pages/postprocessing/PreparedImportPage').then(m => m.PreparedImportPage))
const DataProcessingPage = pageOnDemand(() => import('../pages/postprocessing/DataProcessingPage').then(m => m.DataProcessingPage))
const SampleQueuePage = pageOnDemand(() => import('../pages/sampleQueues/SampleQueuePage').then(m => m.SampleQueuePage))
const DeviceDebugPage = pageOnDemand(() => import('../pages/devices/DeviceDebugPage').then(m => m.DeviceDebugPage))
const SpectroscopyWorkbench = pageOnDemand(() => import('../pages/acquisition/SpectroscopyWorkbench').then(m => m.SpectroscopyWorkbench))
const EvaporationCurvesPage = pageOnDemand(() => import('../pages/acquisition/EvaporationCurvesPage').then(m => m.EvaporationCurvesPage))
const AnalysisPage = pageOnDemand(() => import('../pages/analysis/AnalysisPage').then(m => m.AnalysisPage))

export type WorkspaceTarget = {
  page: Page
  key: string
  view: string | null
  entryView: string | null
  explicitView: boolean
  navigationId: number
  createSample?: boolean
  spectrumFileGroup?: string
  spectrumRecordId?: string
}

type PageContext = {
  target: WorkspaceTarget
  token: string
  user: AuthUser
  identity: WorkbenchIdentity
  health: 'online' | 'offline'
  settings: Settings | null
  about: About | null
  updates: Updates
  currentMethod: CurrentMethodState | null
  capabilities: Capability[]
  entries: NavigationEntry[]
  actionsTarget: HTMLElement | null
  information?: { expanded: boolean; setExpanded: (expanded: boolean) => void }
  methodShortcut: MethodShortcutRequest | null
  sampleEntryRequest: number
  onNavigate: (page: Page) => void
  onNavigateEntry: (entry: NavigationEntry) => void
  onViewChange: (page: Page, view: string) => void
  onMethodViewChange: (view: string) => void
  onAnalysisViewChange: (view: string) => void
  onMethodShortcutHandled: () => void
  switchBlockedReason: () => string | null
  registerDirtyGuard: RegisterDirtyGuard
  guardNavigation: GuardNavigation
  onSpectroscopyLockChange: (reason: string | null) => void
  onSettingsChange: (settings: Settings) => void
  onCurrentMethodChange: (method: CurrentMethodState) => void
  onViewSpectra: (group: string, recordId?: string) => void
  onCurrentRunChange: (run: AnalysisRun | null) => void
  reportSource: ReportSource | null
  onReportSourceChange: (source: ReportSource) => void
  onToast: (message: string) => void
  onOwnPasswordReset: () => void
}

type PageRegistration = {
  shellHeading?: false
  render: (context: PageContext) => ReactElement
}

function spectroscopy(mode: SpectroscopyMode): PageRegistration {
  return {
    shellHeading: false,
    render: ({ target, token, user, entries, currentMethod, onNavigateEntry, onViewSpectra, onSpectroscopyLockChange, onToast }) => (
      <SpectroscopyWorkbench mode={mode} view={mode === 'dispersion' && target.view === 'curve' ? 'curve' : 'capture'}
        sampleRequest={target.createSample ? target.navigationId : undefined}
        token={token} permissions={user.permissions} entries={entries} currentMethod={currentMethod}
        onNavigate={onNavigateEntry} onViewSpectra={onViewSpectra} onLockChange={onSpectroscopyLockChange} onToast={onToast} />
    )
  }
}

function dataProcessing(page: 'postprocessing' | 'reports'): PageRegistration {
  return {
    shellHeading: page === 'reports' ? false : undefined,
    render: ({ target, identity, token, user, registerDirtyGuard, reportSource, onReportSourceChange, onViewChange, onToast }) => (
      <DataProcessingPage {...identity} registerDirtyGuard={registerDirtyGuard} token={token} page={page} initialView={target.view}
        reportSource={reportSource} onReportSourceChange={onReportSourceChange}
        permissions={user.permissions} onViewChange={(view) => onViewChange('reports', view)} onToast={onToast} />
    )
  }
}

const deviceDebug: PageRegistration = {
  shellHeading: false,
  render: ({ target, token, user, settings, onSettingsChange, onViewChange, onToast }) => (
    <DeviceDebugPage token={token} permissions={user.permissions} settings={settings}
      initialView={target.page === 'mercury-calibration' ? 'alignment' : target.view}
      onSettingsChange={onSettingsChange} onViewChange={view => onViewChange('acquisition', view)} onToast={onToast} />
  )
}

// Select a React element so aliases and adjacent views can share the component instance.
export const workspacePages: Record<Page, PageRegistration> = {
  workspace: {
    render: ({ token, user, health, currentMethod, capabilities, entries, onNavigate, onToast }) => (
      <Workspace token={token} health={health} canClearEvents={user.permissions.includes('runtime-events.write')}
        canReadDevices={user.permissions.includes('devices.read')} currentMethod={currentMethod}
        capabilities={capabilities} entries={entries} onNavigate={onNavigate} onToast={onToast} />
    )
  },
  methods: {
    shellHeading: false,
    render: ({ target, identity, token, user, currentMethod, methodShortcut, onMethodShortcutHandled, onMethodViewChange,
      onCurrentMethodChange, switchBlockedReason, registerDirtyGuard, guardNavigation, onToast }) => (
      <MethodsPage {...identity} token={token} currentUser={user} currentMethod={currentMethod}
        initialSection={target.entryView} explicitInitialSection={target.explicitView} navigationId={target.navigationId}
        shortcut={methodShortcut} onShortcutHandled={onMethodShortcutHandled} onViewChange={onMethodViewChange}
        onCurrentMethodChange={onCurrentMethodChange} switchBlockedReason={switchBlockedReason}
        registerDirtyGuard={registerDirtyGuard} guardNavigation={guardNavigation} onToast={onToast} />
    )
  },
  migration: {
    shellHeading: false,
    render: ({ token, user, onToast }) => <MigrationWorkspace token={token} currentUser={user} onToast={onToast} />
  },
  spectra: {
    render: ({ target, identity, token, user, actionsTarget, onToast, onNavigate }) => (
      <SpectrumViewerPage userId={user.id} permissionsKey={identity.permissionsKey} token={token}
        initialFileGroup={target.spectrumFileGroup} initialRecordId={target.spectrumRecordId}
        currentMethodVersionId={identity.methodVersionId ?? undefined} actionsTarget={actionsTarget}
        canExport={user.permissions.includes('spectra.export')} canNumberSamples={user.permissions.includes('samples.write')} canUseSampleFiles={user.permissions.includes('analysis.execute')}
        onToast={onToast} onClose={() => onNavigate('workspace')} />
    )
  },
  'prepared-import': {
    render: ({ token, user, currentMethod, onToast, onViewSpectra }) => (
      <PreparedImportPage token={token} currentMethod={currentMethod} canWrite={user.permissions.includes('postprocessing.write')}
        onToast={onToast} onViewSpectra={onViewSpectra} />
    )
  },
  postprocessing: dataProcessing('postprocessing'),
  reports: dataProcessing('reports'),
  samples: {
    render: ({ token, onToast, sampleEntryRequest, registerDirtyGuard }) =>
      <SampleQueuePage token={token} onToast={onToast} entryRequest={sampleEntryRequest} registerDirtyGuard={registerDirtyGuard} />
  },
  acquisition: deviceDebug,
  'mercury-calibration': deviceDebug,
  dispersion: spectroscopy('dispersion'),
  'sample-acquisition': spectroscopy('sample-acquisition'),
  'evaporation-acquisition': spectroscopy('evaporation-acquisition'),
  'evaporation-curves': {
    render: ({ identity, token, user, actionsTarget, onToast, onNavigate }) => (
      <EvaporationCurvesPage token={token} userId={user.id} permissionsKey={identity.permissionsKey}
        currentMethodVersionId={identity.methodVersionId ?? undefined} actionsTarget={actionsTarget}
        canExport={user.permissions.includes('spectra.export')} onToast={onToast} onClose={() => onNavigate('workspace')} />
    )
  },
  analysis: {
    shellHeading: false,
    render: ({ target, identity, token, user, onAnalysisViewChange, information, onCurrentRunChange, onToast }) => {
      const view = target.entryView
      const initialView = view === 'quality' || view === 'curve' || view === 'standards' || view === 'samples' ? view : 'raw'
      return (
        <AnalysisPage key={JSON.stringify([identity.userId, identity.permissionsKey, identity.methodVersionId])}
          {...identity} token={token} initialView={initialView} explicitInitialView={target.explicitView && initialView !== 'raw'}
          navigationId={target.navigationId} onViewChange={onAnalysisViewChange} canExecute={user.permissions.includes('analysis.execute')}
          canManageSamples={user.permissions.includes('acquisition.write')}
          canReadConcentrations={user.permissions.includes('acquisition.read') && user.permissions.includes('analysis.read')}
          canIntervene={user.permissions.includes('analysis.intervene')} canQuality={user.permissions.includes('analysis.quality')}
          canCurve={user.permissions.includes('analysis.curve')} canPrint={user.permissions.includes('analysis.print')}
          canReadReports={user.permissions.includes('reports.read')} canWriteReports={user.permissions.includes('reports.write')}
          canExportReports={user.permissions.includes('reports.export')}
          canReadMethods={user.permissions.includes('methods.read')} canSaveMethod={user.permissions.includes('methods.write')} information={information}
          onCurrentRunChange={onCurrentRunChange} onToast={onToast} />
      )
    }
  },
  maintenance: {
    render: ({ token, user, onToast }) => <MaintenancePage token={token} canWrite={user.permissions.includes('maintenance.write')} onToast={onToast} />
  },
  help: { render: ({ token, onToast }) => <HelpPage token={token} onToast={onToast} /> },
  about: { render: ({ about, updates, token, user }) => <AboutPage about={about} updates={updates} token={token} permissions={user.permissions} /> },
  users: { render: ({ token, user, onToast, onOwnPasswordReset, switchBlockedReason }) =>
    <UsersPage token={token} currentUser={user} onToast={onToast}
      onOwnPasswordReset={onOwnPasswordReset} switchBlockedReason={switchBlockedReason} /> }
}
