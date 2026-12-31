import { type FormEvent, useCallback, useEffect, useMemo, useState } from 'react'
import { apiRequest, type ApiContext, type Location, type OrganizationRole, type StaffInvitation, type Team, type TeamMember } from './api'
import { Detail, EmptyCopy, Field, InlineError, PageHeading, StatusPill } from './OperationsPages'
import { StaffPayPanel } from './StaffPayPanel'

const staffRoles: OrganizationRole[] = ['owner', 'manager', 'front_desk', 'specialist', 'maintenance']

export function TeamPage({ apiContext, sessionRole }: { apiContext: ApiContext; sessionRole: OrganizationRole }) {
  const [team, setTeam] = useState<Team>({ members: [], invitations: [] })
  const [locations, setLocations] = useState<Location[]>([])
  const [selectedId, setSelectedId] = useState('')
  const [showForm, setShowForm] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const canManage = sessionRole === 'owner' || sessionRole === 'manager'
  const assignableRoles = staffRoles.filter((role) => role !== 'owner' || sessionRole === 'owner')

  const load = useCallback(async () => {
    try {
      setError('')
      const [nextTeam, nextLocations] = await Promise.all([
        apiRequest<Team>('/api/v1/team', apiContext),
        apiRequest<Location[]>('/api/v1/locations', apiContext),
      ])
      setTeam(nextTeam)
      setLocations(nextLocations)
    } catch (requestError) {
      setError(errorMessage(requestError))
    }
  }, [apiContext])

  useEffect(() => { void load() }, [load])

  const selected = useMemo(
    () => team.members.find((member) => member.membership_id === selectedId) ?? team.members[0],
    [team.members, selectedId],
  )

  async function invite(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const formElement = event.currentTarget
    const form = new FormData(formElement)
    try {
      setBusy(true)
      setError('')
      const invitation = await apiRequest<StaffInvitation>('/api/v1/team/invitations', apiContext, {
        method: 'POST',
        body: {
          full_name: form.get('full_name'),
          email: form.get('email'),
          role: form.get('role'),
          location_ids: form.getAll('location_ids'),
        },
      })
      formElement.reset()
      setShowForm(false)
      setNotice(`Invitation sent to ${invitation.email}. They get access the first time they sign in with that email.`)
      await load()
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  async function revoke(invitation: StaffInvitation) {
    if (!window.confirm(`Cancel the invitation for ${invitation.email}?`)) return
    try {
      setBusy(true)
      setError('')
      await apiRequest<void>(`/api/v1/team/invitations/${invitation.id}`, apiContext, { method: 'DELETE' })
      setNotice(`Invitation for ${invitation.email} canceled.`)
      await load()
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  async function saveMember(member: TeamMember, changes: Partial<Pick<TeamMember, 'role' | 'active' | 'location_ids'>>) {
    try {
      setBusy(true)
      setError('')
      const updated = await apiRequest<TeamMember>(`/api/v1/team/members/${member.membership_id}`, apiContext, { method: 'PATCH', body: changes })
      setTeam((current) => ({ ...current, members: current.members.map((row) => row.membership_id === updated.membership_id ? updated : row) }))
      setNotice(`Saved changes for ${updated.full_name || updated.email}.`)
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  function locationNames(ids: string[]) {
    if (ids.length === 0) return 'All locations'
    return ids.map((id) => locations.find((location) => location.id === id)?.name ?? id).join(', ')
  }

  return (
    <div className="page">
      <PageHeading eyebrow="Staff access" title="Team" description="Invite staff, choose what they can do, and pick which locations they work at.">
        {canManage && <button className="primary-button" onClick={() => setShowForm((open) => !open)}>{showForm ? 'Close form' : 'Invite staff'}</button>}
      </PageHeading>
      {error && <InlineError message={error} onRetry={() => void load()} />}
      {notice && !error && <p className="team-notice">{notice}</p>}
      {showForm && canManage && (
        <form className="operation-form" onSubmit={invite}>
          <Field label="Full name"><input name="full_name" /></Field>
          <Field label="Email"><input name="email" type="email" required /></Field>
          <Field label="Role">
            <select name="role" defaultValue="front_desk">{assignableRoles.map((role) => <option key={role} value={role}>{humanize(role)}</option>)}</select>
          </Field>
          <Field label="Locations" wide>
            <div className="location-checks">
              {locations.map((location) => <label key={location.id}><input type="checkbox" name="location_ids" value={location.id} /> {location.name}</label>)}
            </div>
          </Field>
          <p className="field-hint wide">Owners see every location. Everyone else needs at least one location.</p>
          <div className="form-actions"><button className="primary-button" disabled={busy}>{busy ? 'Sending…' : 'Send invitation'}</button></div>
        </form>
      )}
      <section className="workspace-grid">
        <article className="panel list-panel">
          <div className="panel-heading"><div><span className="eyebrow">Staff</span><h2>{team.members.length} team members</h2></div></div>
          {team.members.length === 0 ? <EmptyCopy text="No staff yet." /> : team.members.map((member) => (
            <button className={member.membership_id === selected?.membership_id ? 'record-row selected' : 'record-row'} key={member.membership_id} onClick={() => setSelectedId(member.membership_id)}>
              <span className="record-avatar">{initials(member.full_name || member.email)}</span>
              <span><strong>{member.full_name || member.email}</strong><small>{humanize(member.role)} · {locationNames(member.location_ids)}</small></span>
              <StatusPill status={member.active ? 'active' : 'inactive'} />
            </button>
          ))}
          {team.invitations.length > 0 && (
            <>
              <h3 className="subsection-heading">Pending invitations</h3>
              {team.invitations.map((invitation) => (
                <div className="record-row" key={invitation.id}>
                  <span className="record-avatar">{initials(invitation.full_name || invitation.email)}</span>
                  <span><strong>{invitation.full_name || invitation.email}</strong><small>{invitation.email} · {humanize(invitation.role)} · {locationNames(invitation.location_ids)}</small></span>
                  {canManage ? <button className="chip danger" disabled={busy} onClick={() => void revoke(invitation)}>Cancel invite</button> : <StatusPill status="pending" />}
                </div>
              ))}
            </>
          )}
        </article>
        <article className="panel detail-panel">
          {!selected ? <EmptyCopy text="Select a team member." /> : (
            <MemberDetail
              key={`${selected.membership_id}-${selected.role}-${selected.active}-${selected.location_ids.join(',')}`}
              member={selected}
              locations={locations}
              roles={assignableRoles}
              canManage={canManage && (selected.role !== 'owner' || sessionRole === 'owner')}
              busy={busy}
              locationNames={locationNames}
              onSave={(changes) => void saveMember(selected, changes)}
            />
          )}
        </article>
      </section>
      {canManage && <StaffPayPanel apiContext={apiContext} />}
    </div>
  )
}

function MemberDetail({ member, locations, roles, canManage, busy, locationNames, onSave }: {
  member: TeamMember
  locations: Location[]
  roles: OrganizationRole[]
  canManage: boolean
  busy: boolean
  locationNames: (ids: string[]) => string
  onSave: (changes: Partial<Pick<TeamMember, 'role' | 'active' | 'location_ids'>>) => void
}) {
  const [role, setRole] = useState<OrganizationRole>(member.role)
  const [locationIds, setLocationIds] = useState<string[]>(member.location_ids)

  function toggleLocation(id: string) {
    setLocationIds((current) => current.includes(id) ? current.filter((value) => value !== id) : [...current, id])
  }

  return (
    <>
      <div className="detail-hero">
        <span className="record-avatar large">{initials(member.full_name || member.email)}</span>
        <div><span className="eyebrow">Team member</span><h2>{member.full_name || member.email}</h2><p>{member.email}</p></div>
      </div>
      <div className="detail-grid">
        <Detail label="Role" value={humanize(member.role)} />
        <Detail label="Locations" value={locationNames(member.location_ids)} />
        <Detail label="Access" value={member.active ? 'Active' : 'Turned off'} />
      </div>
      {canManage && (
        <>
          <div className="status-actions"><span>Role</span>{roles.map((value) => <button key={value} className={role === value ? 'chip active' : 'chip'} disabled={busy} onClick={() => setRole(value)}>{humanize(value)}</button>)}</div>
          <div className="status-actions"><span>Locations</span>{locations.map((location) => <button key={location.id} className={locationIds.includes(location.id) ? 'chip active' : 'chip'} disabled={busy} onClick={() => toggleLocation(location.id)}>{location.name}</button>)}</div>
          <div className="form-actions">
            <button className="primary-button" disabled={busy} onClick={() => onSave({ role, location_ids: locationIds })}>Save changes</button>
            <button
              className={member.active ? 'chip danger' : 'secondary-button'}
              disabled={busy}
              onClick={() => {
                if (!member.active || window.confirm(`Turn off CRM access for ${member.full_name || member.email}?`)) onSave({ active: !member.active })
              }}
            >
              {member.active ? 'Turn off access' : 'Turn access back on'}
            </button>
          </div>
        </>
      )}
    </>
  )
}

function initials(value: string) {
  return value.split(/[\s@.]+/).filter(Boolean).slice(0, 2).map((part) => part.slice(0, 1)).join('').toUpperCase()
}
function humanize(value: string) {
  if (value === 'specialist') return 'Doctor'
  if (value === 'client') return 'Patient'
  return value.replace(/_/g, ' ').replace(/\b\w/g, (letter: string) => letter.toUpperCase())
}
function errorMessage(error: unknown) { return error instanceof Error ? error.message : 'Unable to complete this request' }
