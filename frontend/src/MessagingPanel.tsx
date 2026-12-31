import { type FormEvent, useEffect, useState } from 'react'
import { apiRequest, type ApiContext, type MessagingStatus, type MessagingTestResult } from './api'

function hourLabel(hour: number) {
  const suffix = hour < 12 ? 'am' : 'pm'
  return `${hour % 12 === 0 ? 12 : hour % 12}${suffix}`
}

export function MessagingPanel({ apiContext, canManage }: { apiContext: ApiContext; canManage: boolean }) {
  const [state, setState] = useState<MessagingStatus | null>(null)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')

  useEffect(() => {
    apiRequest<MessagingStatus>('/api/v1/settings/messaging', apiContext)
      .then(setState)
      .catch((requestError: unknown) => setError(requestError instanceof Error ? requestError.message : 'Unable to load messaging status'))
  }, [apiContext])

  async function sendTest(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const result = await apiRequest<MessagingTestResult>('/api/v1/settings/messaging/test', apiContext, {
        method: 'POST',
        body: { channel: form.get('channel'), to: form.get('to') },
      })
      if (result.sent) setNotice(result.detail)
      else setError(result.detail)
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Unable to send test')
    } finally {
      setBusy(false)
    }
  }

  const live = Boolean(state?.sending_live && state.outbox_running)
  const rows = state ? [
    { label: 'Email', connected: state.email_connected, detail: state.email_connected ? `Sends from ${state.email_from}` : 'Not connected. Add a Resend account to send email.' },
    { label: 'Texting', connected: state.sms_connected, detail: state.sms_connected ? `Sends from number ending ${state.sms_from}` : 'Not connected. Add a Twilio account to send texts.' },
  ] : []

  return (
    <section className="panel messaging-panel">
      <div className="panel-heading"><div><span className="eyebrow">Client messages and briefings</span><h2>Email and texting</h2>
        <p>{!state ? 'Checking…' : live ? `Messages go out automatically. Owners and managers get the morning briefing by email at ${hourLabel(state.briefing_hour)}.` : 'Sending is off. Messages are saved in the CRM until email or texting is connected.'}</p>
      </div></div>
      {rows.map((row) => (
        <p className="messaging-row" key={row.label}><strong>{row.label}:</strong> <span className={row.connected ? 'status-pill' : 'warning-pill'}>{row.connected ? 'Connected' : 'Not connected'}</span> {row.detail}</p>
      ))}
      {canManage && state && (state.email_connected || state.sms_connected) && (
        <form className="operation-form messaging-test" onSubmit={(event) => void sendTest(event)}>
          <label>Send a test
            <select name="channel" defaultValue={state.email_connected ? 'email' : 'sms'}>
              {state.email_connected && <option value="email">Email</option>}
              {state.sms_connected && <option value="sms">Text</option>}
            </select>
          </label>
          <label>To<input name="to" required placeholder="you@studio.com or (555) 555-0100" /></label>
          <div className="form-actions"><button className="primary-button" disabled={busy}>{busy ? 'Sending…' : 'Send test'}</button></div>
        </form>
      )}
      {notice && <p className="delivery-notice">{notice}</p>}
      {error && <p className="delivery-error">{error}</p>}
    </section>
  )
}
