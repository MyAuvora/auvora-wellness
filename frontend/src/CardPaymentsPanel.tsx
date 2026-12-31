import { useCallback, useEffect, useState } from 'react'
import { apiRequest, type ApiContext, type PaymentSettings } from './api'

export function CardPaymentsPanel({ apiContext, canManage }: { apiContext: ApiContext; canManage: boolean }) {
  const [payments, setPayments] = useState<PaymentSettings | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const run = useCallback(async (action: () => Promise<void>) => {
    setBusy(true)
    setError('')
    try {
      await action()
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Unable to update card payments')
    } finally {
      setBusy(false)
    }
  }, [])

  useEffect(() => {
    const params = new URLSearchParams(window.location.search)
    const returning = params.has('stripe') && canManage
    if (params.has('stripe')) window.history.replaceState(null, '', window.location.pathname)
    void run(async () => {
      setPayments(returning
        ? await apiRequest<PaymentSettings>('/api/v1/settings/payments/stripe/refresh', apiContext, { method: 'POST' })
        : await apiRequest<PaymentSettings>('/api/v1/settings/payments', apiContext))
    })
  }, [apiContext, canManage, run])

  const connect = () => run(async () => {
    const link = await apiRequest<{ url: string }>('/api/v1/settings/payments/stripe/connect', apiContext, { method: 'POST' })
    window.location.assign(link.url)
  })

  let status = 'Checking…'
  if (payments && !payments.platform_configured) status = 'Card payments are not available yet.'
  else if (payments?.charges_enabled) status = 'Connected. Card payments go straight to this studio’s Stripe account.'
  else if (payments?.stripe_account_id) status = 'Stripe setup is not finished yet.'
  else if (payments) status = 'Not connected. Connect a Stripe account to take card payments.'
  const testMode = payments?.publishable_key.startsWith('pk_test_')

  return (
    <section className="panel card-payments-panel">
      <div className="panel-heading"><div><span className="eyebrow">Card payments</span><h2>Stripe</h2><p>{status}</p>{testMode && <p className="stripe-test-hint">Test mode: no real money moves.</p>}</div>
        {canManage && payments?.platform_configured && !payments.charges_enabled && <button className="primary-button" disabled={busy} onClick={() => void connect()}>{payments.stripe_account_id ? 'Finish Stripe setup' : 'Connect Stripe'}</button>}
        {canManage && payments?.charges_enabled && <button className="chip" disabled={busy} onClick={() => void connect()}>Update Stripe details</button>}
      </div>
      {error && <p className="delivery-error">{error}</p>}
    </section>
  )
}
