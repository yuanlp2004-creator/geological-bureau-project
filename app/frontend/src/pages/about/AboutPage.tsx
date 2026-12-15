import { AppIcon } from '../../components/AppIcon'
import { UpdateSettings } from '../../components/SoftwareUpdate'
import type { Updates } from '../../platform/updates'
import { type About } from '../../api'
import { ActivationPanel, SupportPanel } from './DeploymentAccess'
import './deployment-access.css'

export function AboutPage({ about, token, permissions, updates }: {
  about: About | null; token: string; permissions: string[]; updates: Updates
}) {
  return (
    <div className="page-content about-page refined-page remaining-page" data-testid="about-software">
      <section className="surface about-software-card">
        <div className="product-lockup">
          <AppIcon className="product-mark" size={48} />
          <h2>{about?.display_name ?? 'GeoSpectrum'}</h2>
        </div>
        <dl className="about-software-details">
          <div><dt>版本</dt><dd>{about?.version ?? '—'}</dd></div>
          <div><dt>版权</dt><dd>{about?.copyright ?? '—'}</dd></div>
        </dl>
        <UpdateSettings updates={updates} />
      </section>
      {permissions.includes('activation.manage') && <ActivationPanel token={token} />}
      {permissions.includes('support.manage') && <SupportPanel token={token} />}
    </div>
  )
}
