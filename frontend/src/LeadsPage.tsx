import { type FormEvent, useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { apiRequest, type ApiContext, type Lead, type LeadConversion, type LeadSource, type LeadStage, type Location } from './api'
import { Detail, EmptyCopy, Field, InlineError, PageHeading, StatusPill } from './OperationsPages'

const stages: LeadStage[] = ['new', 'contacted', 'trial_booked', 'lost', 'won']
const openStages: LeadStage[] = ['new', 'contacted', 'trial_booked', 'lost']
const sources: LeadSource[] = ['walk_in', 'website', 'phone', 'referral', 'social', 'event', 'other']

export function LeadsPage({ apiContext }: { apiContext: ApiContext }) {
  const [leads, setLeads] = useState<Lead[]>([])
  const [locations, setLocations] = useState<Location[]>([])
  const [stage, setStage] = useState<LeadStage | ''>('')
  const [query, setQuery] = useState('')
  const [selectedId, setSelectedId] = useState('')
  const [showForm, setShowForm] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState<{ text: string; clientLink?: boolean } | null>(null)

  const load = useCallback(async (search = '', stageFilter: LeadStage | '' = '') => {
    try {
      setError('')
      const params = new URLSearchParams()
      if (search.trim()) params.set('query', search.trim())
      if (stageFilter) params.set('stage', stageFilter)
      const [nextLeads, nextLocations] = await Promise.all([
        apiRequest<Lead[]>(`/api/v1/leads${params.size ? `?${params}` : ''}`, apiContext),
        apiRequest<Location[]>('/api/v1/locations', apiContext),
      ])
      setLeads(nextLeads)
      setLocations(nextLocations)
    } catch (requestError) {
      setError(errorMessage(requestError))
    }
  }, [apiContext])

  useEffect(() => { void load('', stage) }, [load, stage])

  const selected = useMemo(() => leads.find((lead) => lead.id === selectedId) ?? leads[0], [leads, selectedId])
  const today = new Date().toISOString().slice(0, 10)
  const dueCount = leads.filter((lead) => lead.next_follow_up_on && lead.next_follow_up_on <= today && !lead.converted_client_id).length

  async function run<T>(action: () => Promise<T>, after: (result: T) => void) {
    try {
      setBusy(true)
      setError('')
      after(await action())
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  function replaceLead(updated: Lead) {
    if (stage && updated.stage !== stage) {
      setLeads((current) => current.filter((lead) => lead.id !== updated.id))
      return
    }
    setLeads((current) => current.some((lead) => lead.id === updated.id) ? current.map((lead) => lead.id === updated.id ? updated : lead) : [updated, ...current])
  }

  function createLead(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const formElement = event.currentTarget
    const form = new FormData(formElement)
    void run(
      () => apiRequest<Lead>('/api/v1/leads', apiContext, { method: 'POST', body: { ...leadBody(form), next_follow_up_on: form.get('next_follow_up_on') || null, notes: form.get('notes') ?? '' } }),
      (lead) => {
        if (stage && lead.stage !== stage) setStage('')
        else replaceLead(lead)
        setSelectedId(lead.id)
        setShowForm(false)
        formElement.reset()
        setNotice({ text: `${lead.first_name} added as a new lead.` })
      },
    )
  }

  function movedNotice(lead: Lead, text: string) {
    return stage && lead.stage !== stage ? `${text} ${lead.first_name} moved to ${humanize(lead.stage)}.` : text
  }

  function locationName(id: string | null) {
    return locations.find((location) => location.id === id)?.name ?? 'Any location'
  }

  return (
    <div className="page">
      <PageHeading eyebrow="Growth" title="Leads" description="Capture prospects, track every follow-up, and turn them into clients in one click.">
        <button className="primary-button" onClick={() => setShowForm((open) => !open)}>{showForm ? 'Close form' : 'Add lead'}</button>
      </PageHeading>
      {error && <InlineError message={error} onRetry={() => void load(query, stage)} />}
      {notice && !error && <p className="team-notice">{notice.text} {notice.clientLink && <Link to="/clients">Open Clients</Link>}</p>}
      {showForm && (
        <form className="operation-form" onSubmit={createLead}>
          <LeadFields locations={locations} />
          <Field label="Next follow-up"><input name="next_follow_up_on" type="date" /></Field>
          <Field label="Notes" wide><textarea name="notes" rows={2} /></Field>
          <div className="form-actions"><button className="primary-button" disabled={busy}>{busy ? 'Saving…' : 'Save lead'}</button></div>
        </form>
      )}
      <div className="status-actions">
        <span>Stage</span>
        <button className={stage === '' ? 'chip active' : 'chip'} onClick={() => setStage('')}>All</button>
        {stages.map((value) => <button key={value} className={stage === value ? 'chip active' : 'chip'} onClick={() => setStage(value)}>{humanize(value)}</button>)}
      </div>
      <form className="filter-bar" onSubmit={(event) => { event.preventDefault(); void load(query, stage) }}>
        <input aria-label="Search leads" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search name, email, phone, or interest" />
        <button className="secondary-button">Search</button>
      </form>
      <section className="workspace-grid">
        <article className="panel list-panel">
          <div className="panel-heading"><div><span className="eyebrow">Pipeline</span><h2>{leads.length} leads{dueCount > 0 ? ` · ${dueCount} due for follow-up` : ''}</h2></div></div>
          {leads.length === 0 ? <EmptyCopy text="No leads match. Add one with the button above." /> : leads.map((lead) => (
            <button className={lead.id === selected?.id ? 'record-row selected' : 'record-row'} key={lead.id} onClick={() => setSelectedId(lead.id)}>
              <span className="record-avatar">{`${lead.first_name.slice(0, 1)}${lead.last_name.slice(0, 1)}`.toUpperCase()}</span>
              <span>
                <strong>{lead.first_name} {lead.last_name}</strong>
                <small className={lead.next_follow_up_on && lead.next_follow_up_on <= today && !lead.converted_client_id ? 'lead-due' : undefined}>
                  {lead.interest || humanize(lead.source)}{lead.next_follow_up_on && !lead.converted_client_id ? ` · follow up ${formatDay(lead.next_follow_up_on)}` : ''}
                </small>
              </span>
              <StatusPill status={lead.stage} />
            </button>
          ))}
        </article>
        <article className="panel detail-panel">
          {!selected ? <EmptyCopy text="Select a lead." /> : (
            <LeadDetail
              key={JSON.stringify(selected)}
              lead={selected}
              locations={locations}
              busy={busy}
              locationName={locationName}
              onUpdate={(body) => void run(() => apiRequest<Lead>(`/api/v1/leads/${selected.id}`, apiContext, { method: 'PATCH', body }), (lead) => { replaceLead(lead); setNotice({ text: movedNotice(lead, 'Lead saved.') }) })}
              onFollowUp={(body) => void run(() => apiRequest<Lead>(`/api/v1/leads/${selected.id}/follow-ups`, apiContext, { method: 'POST', body }), (lead) => { replaceLead(lead); setNotice({ text: movedNotice(lead, 'Follow-up recorded.') }) })}
              onConvert={() => void run(
                () => apiRequest<LeadConversion>(`/api/v1/leads/${selected.id}/convert`, apiContext, { method: 'POST' }),
                (result) => {
                  replaceLead(result.lead)
                  setNotice({ text: result.existing_client ? `${result.lead.first_name} already had a client profile; the lead is now linked to it.` : `${result.lead.first_name} is now a client.`, clientLink: true })
                },
              )}
            />
          )}
        </article>
      </section>
    </div>
  )
}

function LeadDetail({ lead, locations, busy, locationName, onUpdate, onFollowUp, onConvert }: {
  lead: Lead
  locations: Location[]
  busy: boolean
  locationName: (id: string | null) => string
  onUpdate: (body: Record<string, unknown>) => void
  onFollowUp: (body: Record<string, unknown>) => void
  onConvert: () => void
}) {
  const [editing, setEditing] = useState(false)
  const converted = lead.converted_client_id !== null

  function submitEdit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    onUpdate(leadBody(new FormData(event.currentTarget)))
  }

  function submitFollowUp(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    onFollowUp({ note: form.get('note'), next_follow_up_on: form.get('next_follow_up_on') || null, stage: form.get('stage') || null })
  }

  return (
    <>
      <div className="detail-hero">
        <span className="record-avatar large">{`${lead.first_name.slice(0, 1)}${lead.last_name.slice(0, 1)}`.toUpperCase()}</span>
        <div><span className="eyebrow">Lead</span><h2>{lead.first_name} {lead.last_name}</h2><p>{lead.email || 'No email'} · {lead.phone || 'No phone'}</p></div>
        {!converted && <button className="secondary-button" onClick={() => setEditing((open) => !open)}>{editing ? 'Cancel edit' : 'Edit details'}</button>}
      </div>
      {editing ? (
        <form className="operation-form settings-location-form" onSubmit={submitEdit}>
          <LeadFields lead={lead} locations={locations} />
          <div className="form-actions"><button className="primary-button" disabled={busy}>Save details</button></div>
        </form>
      ) : (
        <div className="detail-grid">
          <Detail label="Stage" value={humanize(lead.stage)} />
          <Detail label="Source" value={humanize(lead.source)} />
          <Detail label="Interested in" value={lead.interest || 'Not noted'} />
          <Detail label="Location" value={locationName(lead.location_id)} />
          <Detail label="Next follow-up" value={lead.next_follow_up_on ? formatDay(lead.next_follow_up_on) : 'Not scheduled'} />
          <Detail label="Last contacted" value={lead.last_contacted_at ? new Date(lead.last_contacted_at).toLocaleDateString() : 'Never'} />
        </div>
      )}
      {converted ? (
        <p className="team-notice">This lead is now a client. <Link to="/clients">Open Clients</Link></p>
      ) : (
        <>
          <div className="status-actions"><span>Move to</span>{openStages.map((value) => <button key={value} className={lead.stage === value ? 'chip active' : 'chip'} disabled={busy} onClick={() => onUpdate({ stage: value })}>{humanize(value)}</button>)}</div>
          <h3 className="subsection-heading">Record a follow-up</h3>
          <form className="operation-form" onSubmit={submitFollowUp}>
            <Field label="What happened" wide><textarea name="note" rows={2} required placeholder="Called, left voicemail, booked intro float…" /></Field>
            <Field label="Next follow-up"><input name="next_follow_up_on" type="date" /></Field>
            <Field label="New stage"><select name="stage" defaultValue=""><option value="">Keep current</option>{openStages.map((value) => <option key={value} value={value}>{humanize(value)}</option>)}</select></Field>
            <div className="form-actions">
              <button className="primary-button" disabled={busy}>Save follow-up</button>
              <button type="button" className="secondary-button" disabled={busy} onClick={() => { if (window.confirm(`Create a client profile for ${lead.first_name} ${lead.last_name}?`)) onConvert() }}>Convert to client</button>
            </div>
          </form>
        </>
      )}
      <div className="notes-box"><span>History</span><p style={{ whiteSpace: 'pre-line' }}>{lead.notes || 'No notes yet.'}</p></div>
    </>
  )
}

function LeadFields({ lead, locations }: { lead?: Lead; locations: Location[] }) {
  return (
    <>
      <Field label="First name"><input name="first_name" defaultValue={lead?.first_name} required /></Field>
      <Field label="Last name"><input name="last_name" defaultValue={lead?.last_name} /></Field>
      <Field label="Email"><input name="email" type="email" defaultValue={lead?.email} /></Field>
      <Field label="Phone"><input name="phone" defaultValue={lead?.phone} /></Field>
      <Field label="Zip code"><input name="postal_code" defaultValue={lead?.postal_code} autoComplete="postal-code" /></Field>
      <Field label="City"><input name="city" defaultValue={lead?.city} /></Field>
      <Field label="Source"><select name="source" defaultValue={lead?.source ?? 'walk_in'}>{sources.map((value) => <option key={value} value={value}>{humanize(value)}</option>)}</select></Field>
      <Field label="Interested in"><input name="interest" defaultValue={lead?.interest} placeholder="Float, sauna, membership…" /></Field>
      <Field label="Location"><select name="location_id" defaultValue={lead?.location_id ?? ''}><option value="">Any location</option>{locations.map((location) => <option key={location.id} value={location.id}>{location.name}</option>)}</select></Field>
    </>
  )
}

function leadBody(form: FormData) {
  return {
    first_name: form.get('first_name'),
    last_name: form.get('last_name') ?? '',
    email: form.get('email') ?? '',
    phone: form.get('phone') ?? '',
    postal_code: form.get('postal_code') ?? '',
    city: form.get('city') ?? '',
    source: form.get('source'),
    interest: form.get('interest') ?? '',
    location_id: form.get('location_id') || null,
  }
}
function formatDay(value: string) { return new Date(`${value}T12:00:00`).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' }) }
function humanize(value: string) { return value.replace(/_/g, ' ').replace(/\b\w/g, (letter: string) => letter.toUpperCase()) }
function errorMessage(error: unknown) { return error instanceof Error ? error.message : 'Unable to complete this request' }
