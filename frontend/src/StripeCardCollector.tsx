import { type FormEvent, useEffect, useState } from 'react'
import { Elements, PaymentElement, useElements, useStripe } from '@stripe/react-stripe-js'
import { loadStripe, type Stripe } from '@stripe/stripe-js'
import { apiRequest, type ApiContext, type Invoice, type PaymentSettings } from './api'

const stripeClients = new Map<string, Promise<Stripe | null>>()

function stripeFor(publishableKey: string, stripeAccount: string) {
  const key = `${publishableKey}:${stripeAccount}`
  let client = stripeClients.get(key)
  if (!client) {
    client = loadStripe(publishableKey, { stripeAccount })
    stripeClients.set(key, client)
  }
  return client
}

interface CollectorProps {
  apiContext: ApiContext
  paymentId: string
  clientSecret: string
  onComplete: (invoice: Invoice) => void
  onCancel: () => void
}

export function StripeCardCollector({ apiContext, paymentId, clientSecret, onComplete, onCancel }: CollectorProps) {
  const [settings, setSettings] = useState<PaymentSettings | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    apiRequest<PaymentSettings>('/api/v1/settings/payments', apiContext)
      .then(setSettings)
      .catch((requestError: unknown) => setError(requestError instanceof Error ? requestError.message : 'Unable to load card payments'))
  }, [apiContext])

  let body
  if (error) body = <p className="delivery-error">{error}</p>
  else if (!settings) body = <p>Loading secure card form…</p>
  else if (!settings.publishable_key || !settings.stripe_account_id) body = <p className="delivery-error">Card payments are not set up for this studio yet. Connect Stripe in Settings.</p>
  else body = (
    <Elements stripe={stripeFor(settings.publishable_key, settings.stripe_account_id)} options={{ clientSecret }}>
      <CardForm apiContext={apiContext} paymentId={paymentId} testMode={settings.publishable_key.startsWith('pk_test_')} onComplete={onComplete} onCancel={onCancel} />
    </Elements>
  )

  return (
    <div className="stripe-card-collector" role="dialog" aria-label="Collect card payment">
      <div className="safety-heading"><div><span className="eyebrow">Card payment</span><h3>Enter card details</h3></div><button type="button" className="chip" onClick={onCancel}>Close</button></div>
      {body}
    </div>
  )
}

function CardForm({ apiContext, paymentId, testMode, onComplete, onCancel }: Omit<CollectorProps, 'clientSecret'> & { testMode: boolean }) {
  const stripe = useStripe()
  const elements = useElements()
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (!stripe || !elements) return
    setSubmitting(true)
    setError('')
    try {
      const result = await stripe.confirmPayment({ elements, redirect: 'if_required' })
      if (result.error) {
        setError(result.error.message ?? 'The card was not accepted')
        return
      }
      onComplete(await apiRequest<Invoice>(`/api/v1/payments/${paymentId}/sync`, apiContext, { method: 'POST' }))
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Unable to complete the card payment')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <form className="stripe-card-form" onSubmit={(event) => void submit(event)}>
      <PaymentElement />
      {testMode && <p className="stripe-test-hint">Test mode: use card 4242 4242 4242 4242, any future expiry date and any CVC. No real money is charged.</p>}
      {error && <p className="delivery-error">{error}</p>}
      <div className="form-actions">
        <button type="button" className="chip" onClick={onCancel} disabled={submitting}>Cancel</button>
        <button className="primary-button" disabled={!stripe || submitting}>{submitting ? 'Processing…' : 'Charge card'}</button>
      </div>
    </form>
  )
}
