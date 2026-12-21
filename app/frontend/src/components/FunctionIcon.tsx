import type { NavigationEntry } from '../navigation'
import functions from '../assets/toolbar/functions.svg?no-inline'
import brand from '../assets/brand/geospectrum.png'

export type FunctionIconName =
  | 'new-method' | 'open-method' | 'save-as' | 'conditions' | 'lines' | 'samples' | 'acquisition'
  | 'analysis' | 'print' | 'dispersion-acquisition' | 'evaporation-acquisition' | 'dispersion-curve'
  | 'evaporation-curve' | 'spectra' | 'workspace' | 'users' | 'audit' | 'import-methods'
  | 'import-spectra' | 'import-results' | 'devices' | 'rotation' | 'mercury' | 'recalculate'
  | 'maintenance' | 'help' | 'tools' | 'about'

// One presentation mapping keeps menu, toolbar and home shortcuts consistent.
export const navigationEntryIcons: Readonly<Record<string, FunctionIconName>> = {
  'workspace.overview': 'workspace',
  'methods.lifecycle': 'conditions',
  'methods.lines': 'lines',
  'methods.print-preview': 'print',
  'analysis-tests.samples': 'samples',
  'analysis-tests.dispersion': 'dispersion-acquisition',
  'analysis-tests.dispersion-curves': 'dispersion-curve',
  'analysis-tests.evaporation': 'evaporation-acquisition',
  'analysis-tests.acquisition': 'acquisition',
  'analysis-tests.evaporation-curves': 'evaporation-curve',
  'analysis-tests.spectra': 'spectra',
  'analysis-tests.hardware': 'rotation',
  'analysis-tests.raw': 'analysis',
  'data.recalculate': 'recalculate',
  'tools.prepared-import': 'import-spectra',
  'data.reports': 'print',
  'tools.devices': 'devices',
  'tools.alignment': 'mercury',
  'tools.mercury': 'mercury',
  'tools.legacy-migration': 'import-methods',
  'system.maintenance': 'maintenance',
  'system.users': 'users',
  'system.audit': 'audit',
  'help.offline': 'help',
  'help.about': 'about'
}

export function iconForEntry(entry: NavigationEntry): FunctionIconName {
  return navigationEntryIcons[entry.key] ?? 'tools'
}

export function FunctionIcon({ name, size = 24, className = '' }: {
  name: FunctionIconName
  size?: number
  className?: string
}) {
  return <img className={`function-icon ${className}`} data-icon={name} src={name === 'about' ? brand : `${functions}#${name}`} width={size} height={size}
    alt="" aria-hidden="true" draggable={false} />
}
