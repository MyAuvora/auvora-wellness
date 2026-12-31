import { type FormEvent, useCallback, useEffect, useMemo, useState } from 'react'
import { CardPaymentsPanel } from './CardPaymentsPanel'
import { MessagingPanel } from './MessagingPanel'
import { QuickBooksPanel } from './QuickBooksPanel'
import { apiRequest, type ApiContext, type LocationHoursEntry, type LocationSettings, type StudioSettings } from './api'
import { EmptyCopy, Field, InlineError, PageHeading, StatusPill } from './OperationsPages'

const timeZones = [
  'America/New_York',
  'America/Chicago',
  'America/Denver',
  'America/Phoenix',
  'America/Los_Angeles',
  'America/Anchorage',
  'Pacific/Honolulu',
  'America/Puerto_Rico',
  'America/Toronto',
  'America/Vancouver',
  'Europe/London',
  'Australia/Sydney',
]
const weekdays = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']

export function SettingsPage({ apiContext }: { apiContext: ApiContext }) {
  const [settings, setSettings] = useState<StudioSettings | null>(null)
  const [selectedId, setSelectedId] = useState('')
  const [showNewLocation, setShowNewLocation] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const load = useCallback(async () => {
    try {
      setError('')
      setSettings(await apiRequest<StudioSettings>('/api/v1/settings', apiContext))
    } catch (requestError) {
      setError(errorMessage(requestError))
    }
  }, [apiContext])

  useEffect(() => { void load() }, [load])

  const selected = useMemo(
    () => settings?.locations.find((location) => location.id === selectedId) ?? settings?.locations[0],
    [settings, selectedId],
  )

  async function run<T>(action: () => Promise<T>, success: string, after?: (result: T) => void) {
    try {
      setBusy(true)
      setError('')
      const result = await action()
      after?.(result)
      setNotice(success)
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  function replaceLocation(updated: LocationSettings) {
    setSettings((current) => current && ({
      ...current,
      locations: current.locations.some((row) => row.id === updated.id)
        ? current.locations.map((row) => row.id === updated.id ? updated : row)
        : [...current.locations, updated],
    }))
  }

  function saveStudio(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    void run(
      () => apiRequest<StudioSettings['organization']>('/api/v1/settings/organization', apiContext, {
        method: 'PATCH',
        body: { name: form.get('name'), descriptor: form.get('descriptor'), timezone: form.get('timezone') },
      }),
      'Studio details saved. Reload the page to see a new name or time zone everywhere.',
      (organization) => setSettings((current) => current && { ...current, organization }),
    )
  }

  function createLocation(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const formElement = event.currentTarget
    void run(
      () => apiRequest<LocationSettings>('/api/v1/settings/locations', apiContext, { method: 'POST', body: locationBody(new FormData(formElement)) }),
      'Location added. Set its hours below, then add rooms and equipment on the Resources page.',
      (location) => {
        replaceLocation(location)
        setSelectedId(location.id)
        setShowNewLocation(false)
      },
    )
  }

  if (!settings) {
    return <div className="page">{error ? <InlineError message={error} onRetry={() => void load()} /> : <EmptyCopy text="Loading settings…" />}</div>
  }
  const organization = settings.organization

  return (
    <div className="page">
      <PageHeading eyebrow="Studio setup" title="Settings" description="Studio name, time zone, locations, addresses, and opening hours.">
        {settings.can_manage_organization && <button className="primary-button" onClick={() => setShowNewLocation((open) => !open)}>{showNewLocation ? 'Close form' : 'Add location'}</button>}
      </PageHeading>
      {error && <InlineError message={error} onRetry={() => void load()} />}
      {notice && !error && <p className="team-notice">{notice}</p>}

      <form className="operation-form" key={`${organization.name}-${organization.timezone}`} onSubmit={saveStudio}>
        <Field label="Studio name"><input name="name" defaultValue={organization.name} required disabled={!settings.can_manage_organization} /></Field>
        <Field label="Tagline"><input name="descriptor" defaultValue={organization.descriptor} disabled={!settings.can_manage_organization} /></Field>
        <Field label="Studio time zone"><TimeZoneSelect name="timezone" value={organization.timezone} disabled={!settings.can_manage_organization} /></Field>
        <Field label="Booking link"><input value={`${window.location.origin}/book/${organization.slug}`} readOnly /></Field>
        <Field label="Client portal link"><input value={`${window.location.origin}/portal/${organization.slug}`} readOnly /></Field>
        {settings.can_manage_organization
          ? <div className="form-actions"><button className="primary-button" disabled={busy}>{busy ? 'Saving…' : 'Save studio details'}</button></div>
          : <p className="field-hint">Only the studio owner can change these details.</p>}
      </form>

      {showNewLocation && (
        <form className="operation-form" onSubmit={createLocation}>
          <LocationFields defaultTimeZone={organization.timezone} />
          <div className="form-actions"><button className="primary-button" disabled={busy}>{busy ? 'Saving…' : 'Save location'}</button></div>
        </form>
      )}

      <CardPaymentsPanel apiContext={apiContext} canManage={settings.can_manage_organization} />
      <MessagingPanel apiContext={apiContext} canManage={settings.can_manage_organization} />
      <QuickBooksPanel apiContext={apiContext} canManage={settings.can_manage_organization} />
      <section className="workspace-grid">
        <article className="panel list-panel">
          <div className="panel-heading"><div><span className="eyebrow">Locations</span><h2>{settings.locations.length} locations</h2></div></div>
          {settings.locations.length === 0 ? <EmptyCopy text="No locations yet." /> : settings.locations.map((location) => (
            <button className={location.id === selected?.id ? 'record-row selected' : 'record-row'} key={location.id} onClick={() => setSelectedId(location.id)}>
              <span className="record-avatar">{location.name.slice(0, 2).toUpperCase()}</span>
              <span><strong>{location.name}</strong><small>{[location.city, location.region].filter(Boolean).join(', ') || 'No address yet'}</small></span>
              <StatusPill status={location.active ? 'active' : 'inactive'} />
            </button>
          ))}
        </article>
        <article className="panel detail-panel">
          {!selected ? <EmptyCopy text="Select a location." /> : (
            <LocationDetail
              key={JSON.stringify(selected)}
              location={selected}
              canManage={settings.can_manage_locations}
              busy={busy}
              onSaveDetails={(body) => void run(
                () => apiRequest<LocationSettings>(`/api/v1/settings/locations/${selected.id}`, apiContext, { method: 'PATCH', body }),
                'Location details saved.',
                replaceLocation,
              )}
              onSaveHours={(days) => void run(
                () => apiRequest<LocationSettings>(`/api/v1/settings/locations/${selected.id}/hours`, apiContext, { method: 'PUT', body: { days } }),
                'Opening hours saved. Online booking now uses these hours.',
                replaceLocation,
              )}
            />
          )}
        </article>
      </section>
    </div>
  )
}

function LocationDetail({ location, canManage, busy, onSaveDetails, onSaveHours }: {
  location: LocationSettings
  canManage: boolean
  busy: boolean
  onSaveDetails: (body: Record<string, unknown>) => void
  onSaveHours: (days: LocationHoursEntry[]) => void
}) {
  const [hours, setHours] = useState<LocationHoursEntry[]>(location.hours)

  function updateDay(day: number, changes: Partial<LocationHoursEntry>) {
    setHours((current) => current.map((entry) => entry.day_of_week === day ? { ...entry, ...changes } : entry))
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    onSaveDetails(locationBody(new FormData(event.currentTarget)))
  }

  return (
    <>
      <div className="detail-hero">
        <span className="record-avatar large">{location.name.slice(0, 2).toUpperCase()}</span>
        <div><span className="eyebrow">Location</span><h2>{location.name}</h2><p>{location.active ? 'Open for booking' : 'Closed — hidden from booking and schedules'}</p></div>
      </div>
      <form className="operation-form settings-location-form" onSubmit={submit}>
        <LocationFields location={location} disabled={!canManage} />
        {canManage && (
          <div className="form-actions">
            <button className="primary-button" disabled={busy}>Save details</button>
            <button
              type="button"
              className={location.active ? 'chip danger' : 'secondary-button'}
              disabled={busy}
              onClick={() => {
                if (!location.active || window.confirm(`Close ${location.name}? It will be hidden from booking and schedules.`)) onSaveDetails({ active: !location.active })
              }}
            >
              {location.active ? 'Close location' : 'Reopen location'}
            </button>
          </div>
        )}
      </form>
      <h3 className="subsection-heading">Opening hours</h3>
      <div className="hours-grid">
        {hours.map((entry) => (
          <div className="hours-row" key={entry.day_of_week}>
            <strong>{weekdays[entry.day_of_week]}</strong>
            <label><input type="checkbox" checked={!entry.closed} disabled={!canManage} onChange={(event) => updateDay(entry.day_of_week, { closed: !event.target.checked })} /> Open</label>
            <input type="time" aria-label={`${weekdays[entry.day_of_week]} opens`} value={entry.opens_at.slice(0, 5)} disabled={!canManage || entry.closed} onChange={(event) => updateDay(entry.day_of_week, { opens_at: event.target.value })} />
            <input type="time" aria-label={`${weekdays[entry.day_of_week]} closes`} value={entry.closes_at.slice(0, 5)} disabled={!canManage || entry.closed} onChange={(event) => updateDay(entry.day_of_week, { closes_at: event.target.value })} />
          </div>
        ))}
      </div>
      {canManage && <div className="form-actions"><button className="primary-button" disabled={busy} onClick={() => onSaveHours(hours)}>Save hours</button></div>}
    </>
  )
}

function LocationFields({ location, defaultTimeZone, disabled }: { location?: LocationSettings; defaultTimeZone?: string; disabled?: boolean }) {
  return (
    <>
      <Field label="Location name"><input name="name" defaultValue={location?.name} required disabled={disabled} /></Field>
      <Field label="Time zone"><TimeZoneSelect name="timezone" value={location?.timezone ?? defaultTimeZone ?? 'America/New_York'} disabled={disabled} /></Field>
      <Field label="Phone"><input name="phone" defaultValue={location?.phone} disabled={disabled} /></Field>
      <Field label="Street address"><input name="address_line1" defaultValue={location?.address_line1} disabled={disabled} /></Field>
      <Field label="Suite / unit"><input name="address_line2" defaultValue={location?.address_line2} disabled={disabled} /></Field>
      <Field label="City"><input name="city" defaultValue={location?.city} disabled={disabled} /></Field>
      <Field label="State"><input name="region" defaultValue={location?.region} disabled={disabled} /></Field>
      <Field label="ZIP code"><input name="postal_code" defaultValue={location?.postal_code} disabled={disabled} /></Field>
    </>
  )
}

function TimeZoneSelect({ name, value, disabled }: { name: string; value: string; disabled?: boolean }) {
  const options = timeZones.includes(value) ? timeZones : [value, ...timeZones]
  return <select name={name} defaultValue={value} disabled={disabled}>{options.map((zone) => <option key={zone} value={zone}>{zone.replace(/_/g, ' ')}</option>)}</select>
}

function locationBody(form: FormData) {
  return Object.fromEntries(['name', 'timezone', 'phone', 'address_line1', 'address_line2', 'city', 'region', 'postal_code'].map((key) => [key, form.get(key) ?? '']))
}
function errorMessage(error: unknown) { return error instanceof Error ? error.message : 'Unable to complete this request' }
