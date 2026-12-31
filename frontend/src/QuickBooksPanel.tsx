import { type FormEvent, useEffect, useRef, useState } from 'react'
import { apiRequest, type ApiContext, type QuickBooksStatus, type QuickBooksSyncResult } from './api'

const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? '' : 's'}`

export function QuickBooksPanel({ apiContext, canManage }: { apiContext: ApiContext; canManage: boolean }) {
  const [state, setState] = useState<QuickBooksStatus | null>(null)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [hidden, setHidden] = useState(false)
  const handledCallback = useRef(false)

  useEffect(() => {
    if (handledCallback.current) return
    const params = new URLSearchParams(window.location.search)
    const code = params.get('code')
    const oauthState = params.get('state')
    const realmId = params.get('realmId')
    const denied = params.get('error')
    if ((code && oauthState && realmId) || denied) {
      handledCallback.current = true
      window.history.replaceState(null, '', window.location.pathname)
      if (denied) {
        setError('QuickBooks connection was cancelled.')
      } else if (code && oauthState && realmId) {
        setBusy(true)
        apiRequest<QuickBooksStatus>('/api/v1/quickbooks/callback', apiContext, {
          method: 'POST',
          body: { code, state: oauthState, realm_id: realmId },
        })
          .then((result) => { setState(result); setNotice(`Connected to ${result.company_name || 'QuickBooks'}.`) })
          .catch((requestError: unknown) => setError(requestError instanceof Error ? requestError.message : 'Unable to connect QuickBooks'))
          .finally(() => setBusy(false))
        return
      }
    }
    apiRequest<QuickBooksStatus>('/api/v1/quickbooks', apiContext)
      .then(setState)
      .catch(() => setHidden(true))
  }, [apiContext])

  async function run<T>(action: () => Promise<T>, done: (result: T) => void | Promise<void>) {
    setBusy(true)
    setError('')
    setNotice('')
    try {
      await done(await action())
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'QuickBooks request failed')
    } finally {
      setBusy(false)
    }
  }

  const connect = () => run(
    () => apiRequest<{ authorize_url: string }>('/api/v1/quickbooks/connect', apiContext, { method: 'POST' }),
    (result) => { window.location.assign(result.authorize_url) },
  )

  const sync = () => run(
    () => apiRequest<QuickBooksSyncResult>('/api/v1/quickbooks/sync', apiContext, { method: 'POST' }),
    async (result) => {
      if (result.error) setError(result.error)
      else setNotice(`Sent ${plural(result.sales_receipts, 'sale')}, ${plural(result.refund_receipts, 'refund')} and ${plural(result.customers, 'new customer')}.${result.remaining ? ' More to send: sync again.' : ''}`)
      setState(await apiRequest<QuickBooksStatus>('/api/v1/quickbooks', apiContext))
    },
  )

  const disconnect = () => {
    if (!window.confirm('Disconnect QuickBooks? Nothing already sent is removed from your books.')) return
    void run(
      () => apiRequest<void>('/api/v1/quickbooks', apiContext, { method: 'DELETE' }),
      async () => { setNotice('QuickBooks disconnected.'); setState(await apiRequest<QuickBooksStatus>('/api/v1/quickbooks', apiContext)) },
    )
  }

  const saveStart = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const syncFrom = new FormData(event.currentTarget).get('sync_from')
    void run(
      () => apiRequest<QuickBooksStatus>('/api/v1/quickbooks/settings', apiContext, { method: 'PUT', body: { sync_from: syncFrom } }),
      (result) => { setState(result); setNotice('Start date saved.') },
    )
  }

  const summary = !state
    ? 'Checking…'
    : state.connected
      ? `Sales, payments and refunds are sent to ${state.company_name || 'your QuickBooks company'}${state.auto_sync ? ' automatically' : ' when you press Sync now'}.`
      : state.configured
        ? 'Connect your QuickBooks Online company to send sales, payments and refunds to your books.'
        : 'Not set up yet. QuickBooks needs an Intuit developer app before studios can connect.'

  if (hidden) return null

  return (
    <section className="panel messaging-panel">
      <div className="panel-heading"><div><span className="eyebrow">Accounting</span><h2>QuickBooks Online</h2><p>{summary}</p></div></div>
      {state && (
        <p className="messaging-row"><strong>Status:</strong> <span className={state.connected ? 'status-pill' : 'warning-pill'}>{state.connected ? 'Connected' : 'Not connected'}</span>
          {state.connected && ` ${plural(state.synced_sales, 'sale')}, ${plural(state.synced_refunds, 'refund')} and ${plural(state.synced_customers, 'customer')} sent${state.last_sync_at ? `, last sync ${new Date(state.last_sync_at).toLocaleString()}` : ''}.`}
          {state.environment === 'sandbox' && state.configured && ' (Test company)'}
        </p>
      )}
      {state?.last_error && <p className="delivery-error">Last sync problem: {state.last_error}</p>}
      {canManage && state?.configured && !state.connected && (
        <div className="form-actions"><button className="primary-button" disabled={busy} onClick={() => void connect()}>{busy ? 'Opening…' : 'Connect QuickBooks'}</button></div>
      )}
      {state?.connected && (
        <>
          {canManage && (
            <form className="operation-form messaging-test" onSubmit={saveStart}>
              <label>Send sales from<input name="sync_from" type="date" required defaultValue={state.sync_from ?? ''} key={state.sync_from ?? ''} /></label>
              <div className="form-actions"><button className="secondary-button" disabled={busy}>Save</button></div>
            </form>
          )}
          <div className="form-actions">
            <button className="primary-button" disabled={busy} onClick={() => void sync()}>{busy ? 'Working…' : 'Sync now'}</button>
            {canManage && <button className="secondary-button" disabled={busy} onClick={disconnect}>Disconnect</button>}
          </div>
        </>
      )}
      {notice && <p className="delivery-notice">{notice}</p>}
      {error && <p className="delivery-error">{error}</p>}
    </section>
  )
}
