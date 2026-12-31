import { useEffect, useMemo, useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import { apiRequest, type ApiContext, type SetupStatus, type StudioSignupResult } from './api'

const COMMON_ZONES = ['America/New_York', 'America/Chicago', 'America/Denver', 'America/Phoenix', 'America/Los_Angeles', 'America/Anchorage', 'Pacific/Honolulu']
const HIDDEN_KEY = 'auvora.gettingStartedHidden'

export function CreateStudioPage({ apiContext, onCreated, onSignOut }: { apiContext: ApiContext; onCreated: (clerkOrganizationId: string) => Promise<unknown> | void; onSignOut: () => void }) {
  const browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone
  const zones = useMemo(() => (COMMON_ZONES.includes(browserZone) ? COMMON_ZONES : [browserZone, ...COMMON_ZONES]), [browserZone])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    setBusy(true)
    setError('')
    try {
      const result = await apiRequest<StudioSignupResult>('/api/v1/signup/studio', apiContext, {
        method: 'POST',
        body: { studio_name: String(form.get('studio_name')).trim(), location_name: String(form.get('location_name')).trim(), timezone: String(form.get('timezone')) },
      })
      if (result.clerk_organization_id) await onCreated(result.clerk_organization_id)
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'The studio could not be created')
      setBusy(false)
    }
  }

  return (
    <div className="studio-gate create-studio">
      <span className="eyebrow">Welcome to Auvora</span>
      <strong>Set up your clinic</strong>
      <p>Takes about a minute. You'll be the owner, and you can add treatment rooms, visit types, prices and your team next.</p>
      <form onSubmit={(event) => void submit(event)}>
        <label>Clinic name<input name="studio_name" required minLength={2} maxLength={200} placeholder="Unwind Chiropractic & Wellness" autoFocus /></label>
        <label>First location<input name="location_name" maxLength={200} placeholder="Tampa Clinic (optional)" /></label>
        <label>Time zone<select name="timezone" defaultValue={browserZone}>{zones.map((zone) => <option key={zone} value={zone}>{zone.replace('_', ' ')}</option>)}</select></label>
        {error && <p className="form-error" role="alert">{error}</p>}
        <button className="primary-button" disabled={busy}>{busy ? 'Creating your clinic…' : 'Create clinic'}</button>
      </form>
      <p className="create-studio-note">Joining a clinic that already uses Auvora? Ask the owner to invite you instead.</p>
      <button className="secondary-button" onClick={onSignOut}>Sign out</button>
    </div>
  )
}

export function GettingStartedPanel({ apiContext }: { apiContext: ApiContext }) {
  const [status, setStatus] = useState<SetupStatus | null>(null)
  const [hiddenFor, setHiddenFor] = useState<string[]>(() => window.localStorage.getItem(HIDDEN_KEY)?.split(',') ?? [])

  useEffect(() => {
    apiRequest<SetupStatus>('/api/v1/signup/setup', apiContext).then(setStatus).catch(() => setStatus(null))
  }, [apiContext])

  if (!status || status.complete || hiddenFor.includes(status.organization_id)) return null
  const done = status.steps.filter((step) => step.done).length
  return (
    <section className="panel getting-started">
      <div className="panel-heading">
        <div><span className="eyebrow">Getting started · {done} of {status.steps.length} done</span><h2>Finish setting up your studio</h2></div>
        <button className="secondary-button" onClick={() => { const next = [...hiddenFor, status.organization_id]; window.localStorage.setItem(HIDDEN_KEY, next.join(',')); setHiddenFor(next) }}>Hide</button>
      </div>
      <ol className="getting-started-steps">
        {status.steps.map((step) => (
          <li key={step.key} className={step.done ? 'done' : ''}>
            <span className="step-mark" aria-label={step.done ? 'Done' : 'To do'}>{step.done ? '✓' : ''}</span>
            <div><strong>{step.title}</strong><small>{step.detail}</small></div>
            {!step.done && <Link className="secondary-button" to={step.path}>Set up</Link>}
          </li>
        ))}
      </ol>
    </section>
  )
}
