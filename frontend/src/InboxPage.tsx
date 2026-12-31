import { type FormEvent, useCallback, useEffect, useMemo, useState } from 'react'
import { formatStudioDateTime } from './time'
import {
  apiRequest,
  type ApiContext,
  type Client,
  type CommunicationChannel,
  type CommunicationPreference,
  type CommunicationTemplate,
  type CommunicationThread,
  type CommunicationThreadSummary,
  type Location,
} from './api'

interface InboxPageProps {
  apiContext: ApiContext
  canManage: boolean
}

const blankPreference: CommunicationPreference = {
  client_id: '',
  email_enabled: true,
  sms_enabled: true,
  marketing_email_opt_in: false,
  marketing_sms_opt_in: false,
  email_opted_out_at: null,
  sms_opted_out_at: null,
  updated_at: '',
}

export function InboxPage({ apiContext, canManage }: InboxPageProps) {
  const [threads, setThreads] = useState<CommunicationThreadSummary[]>([])
  const [selectedThread, setSelectedThread] = useState<CommunicationThread | null>(null)
  const [clients, setClients] = useState<Client[]>([])
  const [locations, setLocations] = useState<Location[]>([])
  const [templates, setTemplates] = useState<CommunicationTemplate[]>([])
  const [query, setQuery] = useState('')
  const [composeOpen, setComposeOpen] = useState(false)
  const [templatesOpen, setTemplatesOpen] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const loadThreads = useCallback(async (search = '') => {
    const params = new URLSearchParams()
    if (search.trim()) params.set('query', search.trim())
    const path = `/api/v1/communications/threads${params.size ? `?${params}` : ''}`
    const nextThreads = await apiRequest<CommunicationThreadSummary[]>(path, apiContext)
    setThreads(nextThreads)
    return nextThreads
  }, [apiContext])

  const load = useCallback(async () => {
    try {
      setError('')
      const [nextThreads, nextClients, nextLocations, nextTemplates] = await Promise.all([
        loadThreads(),
        apiRequest<Client[]>('/api/v1/clients', apiContext),
        apiRequest<Location[]>('/api/v1/locations', apiContext),
        apiRequest<CommunicationTemplate[]>('/api/v1/communications/templates', apiContext),
      ])
      setClients(nextClients)
      setLocations(nextLocations)
      setTemplates(nextTemplates)
      if (nextThreads.length > 0) {
        const thread = await apiRequest<CommunicationThread>(
          `/api/v1/communications/threads/${nextThreads[0].id}`,
          apiContext,
        )
        setSelectedThread(thread)
      }
    } catch (requestError) {
      setError(errorMessage(requestError))
    }
  }, [apiContext, loadThreads])

  useEffect(() => { void load() }, [load])

  async function openThread(threadId: string) {
    try {
      setError('')
      const thread = await apiRequest<CommunicationThread>(
        `/api/v1/communications/threads/${threadId}`,
        apiContext,
      )
      setSelectedThread(thread)
      if (thread.unread_count > 0) {
        await apiRequest(`/api/v1/communications/threads/${threadId}`, apiContext, {
          method: 'PATCH',
          body: { mark_read: true },
        })
        setThreads((current) => current.map((item) => item.id === threadId ? { ...item, unread_count: 0 } : item))
        setSelectedThread({ ...thread, unread_count: 0 })
      }
    } catch (requestError) {
      setError(errorMessage(requestError))
    }
  }

  async function refreshSelected() {
    const nextThreads = await loadThreads(query)
    if (selectedThread) {
      const stillExists = nextThreads.some((item) => item.id === selectedThread.id)
      if (stillExists) await openThread(selectedThread.id)
      else setSelectedThread(null)
    }
  }

  async function sendMessage(event: FormEvent<HTMLFormElement>): Promise<boolean> {
    event.preventDefault()
    const formElement = event.currentTarget
    const form = new FormData(formElement)
    const clientId = String(form.get('client_id') || selectedThread?.client_id || '')
    const locationId = String(form.get('location_id') || selectedThread?.location_id || '')
    try {
      setBusy(true)
      setError('')
      await apiRequest('/api/v1/communications/messages', apiContext, {
        method: 'POST',
        body: {
          client_id: clientId,
          location_id: locationId,
          channel: form.get('channel'),
          subject: form.get('subject'),
          body: form.get('body'),
          template_id: form.get('template_id') || null,
          marketing: form.get('marketing') === 'on',
        },
      })
      setComposeOpen(false)
      formElement.reset()
      const nextThreads = await loadThreads(query)
      const matchingThread = nextThreads.find((item) => item.client_id === clientId && item.location_id === locationId)
      if (matchingThread) await openThread(matchingThread.id)
      return true
    } catch (requestError) {
      setError(errorMessage(requestError))
      return false
    } finally {
      setBusy(false)
    }
  }

  async function updateThread(body: { closed?: boolean; mark_read?: boolean }) {
    if (!selectedThread) return
    try {
      setBusy(true)
      setError('')
      const updated = await apiRequest<CommunicationThread>(
        `/api/v1/communications/threads/${selectedThread.id}`,
        apiContext,
        { method: 'PATCH', body },
      )
      setSelectedThread(updated)
      await loadThreads(query)
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  function applyPreference(updated: CommunicationPreference) {
    setSelectedThread((current) => current ? { ...current, preference: updated } : current)
    setThreads((current) => current.map((thread) => (
      thread.client_id === updated.client_id ? { ...thread, preference: updated } : thread
    )))
  }

  async function updatePreference(preference: CommunicationPreference) {
    const preferenceUrl = `/api/v1/communications/clients/${preference.client_id}/preferences`
    try {
      setBusy(true)
      setError('')
      const updated = await apiRequest<CommunicationPreference>(
        preferenceUrl,
        apiContext,
        {
          method: 'PUT',
          body: {
            email_enabled: preference.email_enabled,
            sms_enabled: preference.sms_enabled,
            marketing_email_opt_in: preference.marketing_email_opt_in,
            marketing_sms_opt_in: preference.marketing_sms_opt_in,
            expected_updated_at: preference.updated_at,
          },
        },
      )
      applyPreference(updated)
    } catch (requestError) {
      setError(errorMessage(requestError))
      try {
        applyPreference(await apiRequest<CommunicationPreference>(preferenceUrl, apiContext))
      } catch {
        // Keep the original error visible.
      }
    } finally {
      setBusy(false)
    }
  }

  async function retryMessage(messageId: string) {
    try {
      setBusy(true)
      setError('')
      await apiRequest(`/api/v1/communications/messages/${messageId}/retry`, apiContext, {
        method: 'POST',
      })
      await refreshSelected()
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  async function createTemplate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const formElement = event.currentTarget
    const form = new FormData(formElement)
    try {
      setBusy(true)
      setError('')
      await apiRequest('/api/v1/communications/templates', apiContext, {
        method: 'POST',
        body: {
          location_id: form.get('location_id') || null,
          key: form.get('key'),
          name: form.get('name'),
          channel: form.get('channel'),
          kind: form.get('kind'),
          subject: form.get('subject'),
          body: form.get('body'),
          marketing: form.get('marketing') === 'on',
          active: true,
        },
      })
      setTemplates(await apiRequest<CommunicationTemplate[]>('/api/v1/communications/templates', apiContext))
      formElement.reset()
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  const activePreference = selectedThread?.preference ?? blankPreference
  const selectedLocation = locations.find((location) => location.id === selectedThread?.location_id)

  return (
    <div className="page">
      <section className="page-heading">
        <div><span className="eyebrow">Consent-aware conversations</span><h1>Inbox</h1><p>Coordinate client conversations, operational reminders, delivery status, and follow-up from one workspace.</p></div>
        <div className="heading-actions">
          {canManage && <button className="secondary-button" onClick={() => setTemplatesOpen((open) => !open)}>Templates</button>}
          <button className="primary-button" onClick={() => setComposeOpen((open) => !open)}>New message</button>
        </div>
      </section>
      {error && <InlineError message={error} onRetry={() => void load()} />}
      {templatesOpen && canManage && <TemplateForm locations={locations} busy={busy} onSubmit={createTemplate} />}
      {composeOpen && (
        <MessageForm
          clients={clients}
          locations={locations}
          templates={templates}
          preference={selectedThread?.preference}
          selectedThread={selectedThread}
          busy={busy}
          onSubmit={sendMessage}
        />
      )}
      <section className="inbox-layout">
        <article className="panel inbox-list">
          <div className="filter-bar">
            <input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              onKeyDown={(event) => { if (event.key === 'Enter') void loadThreads(query) }}
              placeholder="Search clients or conversations"
              aria-label="Search inbox"
            />
            <button className="secondary-button" onClick={() => void loadThreads(query)}>Search</button>
          </div>
          <div className="inbox-count"><span>{threads.filter((thread) => !thread.closed).length} open conversations</span><span>{threads.reduce((sum, thread) => sum + thread.unread_count, 0)} unread</span></div>
          {threads.length === 0 ? <EmptyCopy text="No client conversations match this search." /> : threads.map((thread) => (
            <button
              className={selectedThread?.id === thread.id ? 'thread-row selected' : 'thread-row'}
              key={thread.id}
              onClick={() => void openThread(thread.id)}
            >
              <span className="record-avatar">{initials(thread.client_name)}</span>
              <span className="thread-copy">
                <strong>{thread.client_name}</strong>
                <small>{thread.last_message_preview || thread.subject}</small>
                <time>{thread.last_message_at ? formatDateTime(thread.last_message_at) : 'New conversation'}</time>
              </span>
              <span className="thread-signals">
                {thread.unread_count > 0 && <b>{thread.unread_count}</b>}
                {thread.last_message_status && <StatusPill status={thread.last_message_status} />}
                {thread.closed && <span className="closed-label">Closed</span>}
              </span>
            </button>
          ))}
        </article>

        <article className="panel conversation-panel">
          {!selectedThread ? <EmptyCopy text="Choose a conversation or start a new message." /> : (
            <>
              <div className="conversation-heading">
                <div><span className="eyebrow">{selectedLocation?.name ?? 'Studio conversation'}</span><h2>{selectedThread.client_name}</h2><p>{selectedThread.subject}</p></div>
                <button className="secondary-button" disabled={busy} onClick={() => void updateThread({ closed: !selectedThread.closed })}>{selectedThread.closed ? 'Reopen' : 'Close conversation'}</button>
              </div>
              <PreferenceBar preference={activePreference} busy={busy} onChange={(preference) => void updatePreference(preference)} />
              <div className="message-timeline">
                {selectedThread.messages.length === 0 ? <EmptyCopy text="This conversation has no messages yet." /> : selectedThread.messages.map((message) => (
                  <div className={`message-entry ${message.direction}`} key={message.id}>
                    <div className="message-bubble">
                      <div className="message-meta"><span>{humanize(message.channel)} · {humanize(message.kind)}</span><time>{formatDateTime(message.created_at)}</time></div>
                      {message.subject && <strong>{message.subject}</strong>}
                      <p>{message.body}</p>
                      <div className="delivery-row">
                        <StatusPill status={message.status} />
                        {message.attempt_count > 0 && <span>{message.attempt_count} attempt{message.attempt_count === 1 ? '' : 's'}</span>}
                        {message.provider_message_id?.startsWith('demo:') && <span className="demo-delivery" title="Demo mode: marked delivered without contacting an email or SMS provider">Demo · not actually sent</span>}
                        {message.last_error && <span className="delivery-error">{message.last_error}</span>}
                        {message.status === 'failed' && <button disabled={busy} onClick={() => void retryMessage(message.id)}>Retry</button>}
                      </div>
                    </div>
                  </div>
                ))}
              </div>
              <QuickReply
                thread={selectedThread}
                templates={templates}
                busy={busy}
                onSubmit={sendMessage}
              />
            </>
          )}
        </article>
      </section>
    </div>
  )
}

function MessageForm({ clients, locations, templates, preference, selectedThread, busy, onSubmit }: {
  clients: Client[]
  locations: Location[]
  templates: CommunicationTemplate[]
  preference?: CommunicationPreference
  selectedThread: CommunicationThread | null
  busy: boolean
  onSubmit: (event: FormEvent<HTMLFormElement>) => Promise<boolean>
}) {
  const [channel, setChannel] = useState<CommunicationChannel>('email')
  const [subject, setSubject] = useState('')
  const [body, setBody] = useState('')
  const availableTemplates = templates.filter((template) => template.active && template.channel === channel)

  function applyTemplate(templateId: string) {
    const template = templates.find((item) => item.id === templateId)
    if (!template) return
    setSubject(template.subject)
    setBody(template.body)
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    if (await onSubmit(event)) {
      setChannel('email')
      setSubject('')
      setBody('')
    }
  }

  return (
    <form className="operation-form message-compose-form" onSubmit={handleSubmit}>
      <label className="field"><span>Client</span><select name="client_id" defaultValue={selectedThread?.client_id} required disabled={Boolean(selectedThread)}><option value="">Choose client</option>{clients.map((client) => <option key={client.id} value={client.id}>{client.first_name} {client.last_name}</option>)}</select></label>
      <label className="field"><span>Location</span><select name="location_id" defaultValue={selectedThread?.location_id} required disabled={Boolean(selectedThread)}><option value="">Choose location</option>{locations.map((location) => <option key={location.id} value={location.id}>{location.name}</option>)}</select></label>
      <label className="field"><span>Channel</span><select name="channel" value={channel} onChange={(event) => setChannel(event.target.value as CommunicationChannel)}><option value="email">Email</option><option value="sms">SMS</option></select></label>
      <label className="field"><span>Template</span><select name="template_id" defaultValue="" onChange={(event) => applyTemplate(event.target.value)}><option value="">No template</option>{availableTemplates.map((template) => <option key={template.id} value={template.id}>{template.name}</option>)}</select></label>
      <label className="field wide"><span>Subject</span><input name="subject" value={subject} onChange={(event) => setSubject(event.target.value)} /></label>
      <label className="field wide"><span>Message</span><textarea name="body" rows={3} value={body} onChange={(event) => setBody(event.target.value)} required /></label>
      <label className="consent-checkbox"><input name="marketing" type="checkbox" /> Marketing message</label>
      <div className="compose-consent">{consentCopy(preference, channel)}</div>
      <div className="form-actions"><button className="primary-button" disabled={busy}>{busy ? 'Queueing…' : 'Queue message'}</button></div>
    </form>
  )
}

function QuickReply({ thread, templates, busy, onSubmit }: {
  thread: CommunicationThread
  templates: CommunicationTemplate[]
  busy: boolean
  onSubmit: (event: FormEvent<HTMLFormElement>) => Promise<boolean>
}) {
  const [channel, setChannel] = useState<CommunicationChannel>('email')
  const [body, setBody] = useState('')
  const [subject, setSubject] = useState('')
  const availableTemplates = useMemo(() => templates.filter((template) => template.active && template.channel === channel), [channel, templates])

  function applyTemplate(templateId: string) {
    const template = templates.find((item) => item.id === templateId)
    if (!template) return
    setSubject(template.subject)
    setBody(template.body)
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    if (await onSubmit(event)) {
      setChannel('email')
      setSubject('')
      setBody('')
    }
  }

  return (
    <form className="quick-reply" onSubmit={handleSubmit}>
      <input type="hidden" name="client_id" value={thread.client_id} />
      <input type="hidden" name="location_id" value={thread.location_id} />
      <div className="reply-tools">
        <select name="channel" value={channel} onChange={(event) => setChannel(event.target.value as CommunicationChannel)}><option value="email">Email</option><option value="sms">SMS</option></select>
        <select name="template_id" defaultValue="" onChange={(event) => applyTemplate(event.target.value)}><option value="">Quick reply</option>{availableTemplates.map((template) => <option key={template.id} value={template.id}>{template.name}</option>)}</select>
        <input name="subject" value={subject} onChange={(event) => setSubject(event.target.value)} placeholder="Subject" />
      </div>
      <textarea name="body" value={body} onChange={(event) => setBody(event.target.value)} rows={3} placeholder="Write a reply…" required />
      <div className="quick-reply-footer"><span>{consentCopy(thread.preference, channel)}</span><label><input name="marketing" type="checkbox" /> Marketing</label><button className="primary-button" disabled={busy}>{busy ? 'Queueing…' : 'Send'}</button></div>
    </form>
  )
}

function PreferenceBar({ preference, busy, onChange }: {
  preference: CommunicationPreference
  busy: boolean
  onChange: (preference: CommunicationPreference) => void
}) {
  function toggle(key: keyof Pick<CommunicationPreference, 'email_enabled' | 'sms_enabled' | 'marketing_email_opt_in' | 'marketing_sms_opt_in'>) {
    onChange({ ...preference, [key]: !preference[key] })
  }

  return (
    <div className="preference-bar">
      <span>Consent</span>
      <button disabled={busy} className={preference.email_enabled ? 'consent-on' : 'consent-off'} onClick={() => toggle('email_enabled')}>Email {preference.email_enabled ? 'enabled' : 'off'}</button>
      <button disabled={busy} className={preference.sms_enabled ? 'consent-on' : 'consent-off'} onClick={() => toggle('sms_enabled')}>SMS {preference.sms_enabled ? 'enabled' : 'off'}</button>
      <button disabled={busy} className={preference.marketing_email_opt_in ? 'consent-on' : 'consent-off'} onClick={() => toggle('marketing_email_opt_in')}>Email marketing</button>
      <button disabled={busy} className={preference.marketing_sms_opt_in ? 'consent-on' : 'consent-off'} onClick={() => toggle('marketing_sms_opt_in')}>SMS marketing</button>
    </div>
  )
}

function TemplateForm({ locations, busy, onSubmit }: {
  locations: Location[]
  busy: boolean
  onSubmit: (event: FormEvent<HTMLFormElement>) => void
}) {
  return (
    <form className="operation-form template-form" onSubmit={onSubmit}>
      <label className="field"><span>Template name</span><input name="name" required /></label>
      <label className="field"><span>Stable key</span><input name="key" required pattern="[a-z0-9_-]+" placeholder="post_visit_followup" /></label>
      <label className="field"><span>Location</span><select name="location_id"><option value="">All locations</option>{locations.map((location) => <option key={location.id} value={location.id}>{location.name}</option>)}</select></label>
      <label className="field"><span>Channel</span><select name="channel"><option value="email">Email</option><option value="sms">SMS</option></select></label>
      <label className="field"><span>Message kind</span><select name="kind"><option value="manual">Manual</option><option value="appointment_confirmation">Booking confirmation</option><option value="appointment_reminder">Appointment reminder</option><option value="appointment_cancellation">Cancellation</option><option value="intake_reminder">Intake reminder</option><option value="post_visit">Post-visit</option><option value="credit_alert">Membership / credit</option></select></label>
      <label className="field"><span>Subject</span><input name="subject" /></label>
      <label className="field wide"><span>Body</span><textarea name="body" rows={3} required placeholder="Use variables such as {{client_first_name}} and {{location_name}}." /></label>
      <label className="consent-checkbox"><input name="marketing" type="checkbox" /> Marketing template</label>
      <div className="form-actions"><button className="primary-button" disabled={busy}>Save template</button></div>
    </form>
  )
}

function consentCopy(preference: CommunicationPreference | undefined, channel: CommunicationChannel) {
  if (!preference) return 'Consent will be checked before queueing.'
  const enabled = channel === 'email' ? preference.email_enabled : preference.sms_enabled
  return enabled ? `${humanize(channel)} operational messages enabled` : `${humanize(channel)} is opted out; message will be suppressed`
}

function StatusPill({ status }: { status: string }) { return <span className={`status-pill status-${status}`}>{humanize(status)}</span> }
function EmptyCopy({ text }: { text: string }) { return <div className="empty-state compact"><strong>Nothing here yet</strong><span>{text}</span></div> }
function InlineError({ message, onRetry }: { message: string; onRetry: () => void }) { return <div className="inline-error"><span>{message}</span><button onClick={onRetry}>Try again</button></div> }
function humanize(value: string) { return value.replace(/_/g, ' ').replace(/\b\w/g, (letter: string) => letter.toUpperCase()) }
function errorMessage(error: unknown) { return error instanceof Error ? error.message : 'Unable to complete this request' }
function formatDateTime(value: string) { return formatStudioDateTime(value) }
function initials(name: string) { return name.split(' ').map((part) => part.slice(0, 1)).join('').slice(0, 2).toUpperCase() }
