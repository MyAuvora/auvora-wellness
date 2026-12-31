import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react'
import { Link, useParams } from 'react-router-dom'
import {
  apiDownload,
  apiRequest,
  type ClientDocument,
  pickPurchaseAgreement,
  publicApiRequest,
  type ApiContext,
  type Appointment,
  type Availability,
  type AvailabilitySlot,
  type ClientPortalCatalog,
  type ClientPortalCommerce,
  type ClientPortalForms,
  type ClientPortalInvoice,
  type ClientPortalProfile,
  type FormResponseValue,
  type FormTemplate,
  type PublicBookingRequest,
  type PublicBookingResult,
  type PublicStudio,
  type SessionDetails,
} from './api'
import './CustomerExperience.css'
import { AskAuvoraPanel, type AssistantAction } from './AskAuvoraPanel'
import { DemoCardFields } from './DemoCardFields'
import { readDemoCard } from './demoCard'

function tomorrow() {
  return new Date(Date.now() + 86_400_000).toISOString().slice(0, 10)
}

function money(cents: number, currency = 'usd') {
  return new Intl.NumberFormat(undefined, {
    style: 'currency',
    currency: currency.toUpperCase(),
  }).format(cents / 100)
}

function dateTime(value: string, timeZone?: string) {
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: 'medium',
    timeStyle: 'short',
    timeZone,
  }).format(new Date(value))
}

function time(value: string, timeZone?: string) {
  return new Intl.DateTimeFormat(undefined, {
    hour: 'numeric',
    minute: '2-digit',
    timeZone,
  }).format(new Date(value))
}

function CustomerBrand({ studioName }: { studioName: string }) {
  return (
    <header className="customer-header">
      <Link to="/" className="customer-brand">
        <img src="/auvora-logo.png" alt="Auvora" />
        <span><strong>{studioName}</strong><small>Powered by Auvora Wellness</small></span>
      </Link>
    </header>
  )
}

export function PublicBookingPage() {
  const { organizationSlug = 'unwind-chiropractic' } = useParams()
  const [studio, setStudio] = useState<PublicStudio | null>(null)
  const [locationId, setLocationId] = useState('')
  const [serviceId, setServiceId] = useState('')
  const [bookingDate, setBookingDate] = useState(tomorrow)
  const [availability, setAvailability] = useState<Availability | null>(null)
  const [selectedSlot, setSelectedSlot] = useState<AvailabilitySlot | null>(null)
  const [responses, setResponses] = useState<Record<string, Record<string, FormResponseValue>>>({})
  const [signatures, setSignatures] = useState<Record<string, string>>({})
  const [contact, setContact] = useState({
    first_name: '',
    last_name: '',
    email: '',
    phone: '',
    postal_code: '',
    date_of_birth: '',
  })
  const [notes, setNotes] = useState('')
  const [result, setResult] = useState<PublicBookingResult | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [submitting, setSubmitting] = useState(false)
  const [idempotencyKey] = useState(() => crypto.randomUUID())

  useEffect(() => {
    let active = true
    setLoading(true)
    publicApiRequest<PublicStudio>(`/api/public/v1/${organizationSlug}`)
      .then((nextStudio) => {
        if (!active) return
        setStudio(nextStudio)
        const firstLocation = nextStudio.locations[0]
        setLocationId(firstLocation?.id ?? '')
      })
      .catch((requestError) => {
        if (active) setError(requestError instanceof Error ? requestError.message : 'Studio unavailable')
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => { active = false }
  }, [organizationSlug])

  const services = useMemo(
    () => studio?.services.filter((service) => service.location_id === locationId) ?? [],
    [locationId, studio],
  )
  const selectedService = services.find((service) => service.id === serviceId)
  const selectedLocation = studio?.locations.find((location) => location.id === locationId)
  const requiredForms = useMemo(() => {
    if (!studio || !selectedService) return []
    return studio.forms.filter((template) =>
      (!template.location_id || template.location_id === locationId)
      && (!template.modality_id || template.modality_id === selectedService.modality_id),
    )
  }, [locationId, selectedService, studio])

  useEffect(() => {
    if (!services.some((service) => service.id === serviceId)) {
      setServiceId(services[0]?.id ?? '')
    }
    setAvailability(null)
    setSelectedSlot(null)
  }, [locationId, serviceId, services])

  const findTimes = async () => {
    if (!locationId || !serviceId) return
    setError('')
    setSelectedSlot(null)
    try {
      setAvailability(await publicApiRequest<Availability>(
        `/api/public/v1/${organizationSlug}/availability?location_id=${encodeURIComponent(locationId)}&service_id=${encodeURIComponent(serviceId)}&date=${bookingDate}`,
      ))
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Unable to load times')
    }
  }

  const setResponse = (templateId: string, key: string, value: FormResponseValue) => {
    setResponses((current) => ({
      ...current,
      [templateId]: { ...current[templateId], [key]: value },
    }))
  }

  const submitBooking = async (event: FormEvent) => {
    event.preventDefault()
    if (!selectedSlot || !selectedService) {
      setError('Choose an available time before booking.')
      return
    }
    setSubmitting(true)
    setError('')
    const request: PublicBookingRequest = {
      location_id: locationId,
      service_id: selectedService.id,
      resource_id: selectedSlot.resource_ids[0],
      starts_at: selectedSlot.starts_at,
      contact: {
        ...contact,
        date_of_birth: contact.date_of_birth || null,
      },
      form_submissions: requiredForms.map((template) => ({
        template_id: template.id,
        responses: responses[template.id] ?? {},
        signed_name: signatures[template.id] ?? '',
      })),
      notes,
      idempotency_key: idempotencyKey,
    }
    try {
      setResult(await publicApiRequest<PublicBookingResult>(
        `/api/public/v1/${organizationSlug}/bookings`,
        { method: 'POST', body: request },
      ))
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Unable to complete booking')
    } finally {
      setSubmitting(false)
    }
  }

  if (loading) return <CustomerState title="Loading booking" message="Finding your clinic and visit types." />
  if (!studio) return <CustomerState title="Booking unavailable" message={error || 'Clinic not found.'} />
  if (result) {
    return (
      <div className="customer-app">
        <CustomerBrand studioName={studio.name} />
        <main className="customer-main confirmation-page">
          <section className="confirmation-card">
            <span className={`customer-status ${result.outcome}`}>{result.outcome === 'confirmed' ? 'Confirmed' : 'Review pending'}</span>
            <h1>{result.outcome === 'confirmed' ? 'Your clinic visit is reserved.' : 'Your request is being reviewed.'}</h1>
            <p>{result.message}</p>
            <dl>
              <div><dt>Visit type</dt><dd>{selectedService?.name}</dd></div>
              <div><dt>Time</dt><dd>{dateTime(result.appointment.starts_at, selectedLocation?.timezone)}</dd></div>
              <div><dt>Reference</dt><dd>{result.appointment.id.slice(0, 8).toUpperCase()}</dd></div>
            </dl>
            <div className="customer-actions">
              <Link className="customer-primary" to={`/portal/${organizationSlug}`}>Open patient portal</Link>
              <button className="customer-secondary" onClick={() => window.print()}>Print confirmation</button>
            </div>
          </section>
        </main>
      </div>
    )
  }

  return (
    <div className="customer-app">
      <CustomerBrand studioName={studio.name} />
      <main className="customer-main">
        <section className="booking-hero">
          <span>Book your visit</span>
          <h1>Get back to moving well.</h1>
          <p>Choose your clinic location, visit type, and a live available time. We will confirm immediately or let you know if an intake review is needed.</p>
        </section>

        <form className="booking-layout" onSubmit={submitBooking}>
          <div className="booking-content">
            <section className="customer-panel">
              <div className="customer-section-heading"><span>1</span><div><h2>Choose your visit</h2><p>Availability includes treatment room preparation and reset time.</p></div></div>
              <div className="customer-field-grid">
                <label>Clinic location<select value={locationId} onChange={(event) => setLocationId(event.target.value)}>{studio.locations.map((location) => <option key={location.id} value={location.id}>{location.name} · {location.city}</option>)}</select></label>
                <label>Date<input type="date" min={new Date().toISOString().slice(0, 10)} value={bookingDate} onChange={(event) => { setBookingDate(event.target.value); setAvailability(null); setSelectedSlot(null) }} /></label>
              </div>
              <div className="service-grid">
                {services.map((service) => {
                  const modality = studio.modalities.find((item) => item.id === service.modality_id)
                  return <button type="button" className={service.id === serviceId ? 'service-choice selected' : 'service-choice'} key={service.id} onClick={() => setServiceId(service.id)}><span className="service-accent" style={{ background: modality?.accent_color }} /><strong>{service.name}</strong><small>{service.duration_minutes} min · {money(service.price_cents)}</small><p>{service.description}</p></button>
                })}
              </div>
              <button type="button" className="customer-primary find-times" onClick={() => void findTimes()} disabled={!serviceId}>Find available times</button>
              {availability && <div className="time-grid" aria-label="Available appointment times">{availability.slots.length ? availability.slots.map((slot) => <button type="button" key={`${slot.starts_at}-${slot.resource_ids[0]}`} className={selectedSlot?.starts_at === slot.starts_at && selectedSlot.resource_ids[0] === slot.resource_ids[0] ? 'time-choice selected' : 'time-choice'} onClick={() => setSelectedSlot(slot)}>{time(slot.starts_at, availability.timezone)}</button>) : <p className="customer-empty">No openings on this date. Try another day.</p>}</div>}
            </section>

            <section className="customer-panel">
              <div className="customer-section-heading"><span>2</span><div><h2>Your information</h2><p>We use this to create or match your private studio profile.</p></div></div>
              <div className="customer-field-grid">
                <label>First name<input required value={contact.first_name} onChange={(event) => setContact({ ...contact, first_name: event.target.value })} /></label>
                <label>Last name<input required value={contact.last_name} onChange={(event) => setContact({ ...contact, last_name: event.target.value })} /></label>
                <label>Email<input required type="email" value={contact.email} onChange={(event) => setContact({ ...contact, email: event.target.value })} /></label>
                <label>Phone<input type="tel" value={contact.phone} onChange={(event) => setContact({ ...contact, phone: event.target.value })} /></label>
                <label>Zip code<input inputMode="numeric" autoComplete="postal-code" value={contact.postal_code} onChange={(event) => setContact({ ...contact, postal_code: event.target.value })} /></label>
                <label>Date of birth<input type="date" value={contact.date_of_birth} onChange={(event) => setContact({ ...contact, date_of_birth: event.target.value })} /></label>
              </div>
            </section>

            {requiredForms.length > 0 && <section className="customer-panel">
              <div className="customer-section-heading"><span>3</span><div><h2>Safety and readiness</h2><p>Complete the required studio acknowledgements before reserving.</p></div></div>
              <div className="intake-list">{requiredForms.map((template) => <article className="intake-card" key={template.id}><h3>{template.name}</h3><p>{template.body}</p>{template.questions.map((question) => <fieldset key={question.key}><legend>{question.label}{question.required ? ' *' : ''}</legend>{question.type === 'boolean' ? <div className="boolean-options"><label><input required={question.required} type="radio" name={`${template.id}-${question.key}`} checked={responses[template.id]?.[question.key] === true} onChange={() => setResponse(template.id, question.key, true)} /> Yes</label><label><input required={question.required} type="radio" name={`${template.id}-${question.key}`} checked={responses[template.id]?.[question.key] === false} onChange={() => setResponse(template.id, question.key, false)} /> No</label></div> : <textarea required={question.required} value={String(responses[template.id]?.[question.key] ?? '')} onChange={(event) => setResponse(template.id, question.key, event.target.value)} />}</fieldset>)}{template.requires_signature && <label>Signature<input required value={signatures[template.id] ?? ''} onChange={(event) => setSignatures({ ...signatures, [template.id]: event.target.value })} placeholder="Type your full legal name" /></label>}</article>)}</div>
            </section>}

            <section className="customer-panel">
              <div className="customer-section-heading"><span>{requiredForms.length > 0 ? '4' : '3'}</span><div><h2>Finish booking</h2><p>Add an optional note for the studio.</p></div></div>
              <label>Notes<textarea value={notes} onChange={(event) => setNotes(event.target.value)} placeholder="Anything the studio should know before your visit?" /></label>
              {error && <div className="customer-error" role="alert">{error}</div>}
              <button className="customer-primary submit-booking" disabled={submitting || !selectedSlot}>{submitting ? 'Reserving your time…' : selectedSlot ? `Reserve ${time(selectedSlot.starts_at, selectedLocation?.timezone)}` : 'Choose an available time'}</button>
            </section>
          </div>

          <aside className="booking-summary">
            <span>Booking summary</span>
            <h2>{selectedService?.name ?? 'Choose a service'}</h2>
            <p>{studio.locations.find((location) => location.id === locationId)?.name}</p>
            <dl><div><dt>Date</dt><dd>{bookingDate ? new Date(`${bookingDate}T12:00:00`).toLocaleDateString(undefined, { dateStyle: 'medium' }) : '—'}</dd></div><div><dt>Time</dt><dd>{selectedSlot ? time(selectedSlot.starts_at, selectedLocation?.timezone) : 'Choose a time'}</dd></div><div><dt>Duration</dt><dd>{selectedService ? `${selectedService.duration_minutes} min` : '—'}</dd></div><div><dt>Total</dt><dd>{selectedService ? money(selectedService.price_cents) : '—'}</dd></div></dl>
            <small>Payment is handled by the studio. Your card is not required for this demo booking.</small>
          </aside>
        </form>
      </main>
    </div>
  )
}

function CustomerState({ title, message }: { title: string; message: string }) {
  return <div className="customer-state"><img src="/auvora-logo.png" alt="Auvora" /><h1>{title}</h1><p>{message}</p></div>
}

type PortalFormSubmission = ClientPortalForms['submissions'][number]

function PortalFormRow({ template, latest, apiContext, onSubmitted }: { template: FormTemplate; latest?: PortalFormSubmission; apiContext: ApiContext; onSubmitted: () => Promise<void> }) {
  const [open, setOpen] = useState(false)
  const [answers, setAnswers] = useState<Record<string, FormResponseValue>>({})
  const [signedName, setSignedName] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [formError, setFormError] = useState('')
  const expired = Boolean(latest?.expires_at && new Date(latest.expires_at) < new Date())
  const canSubmit = !latest || latest.status === 'rejected' || expired

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setSubmitting(true)
    setFormError('')
    try {
      await apiRequest('/api/v1/client-portal/forms', apiContext, { method: 'POST', body: { template_id: template.id, responses: answers, signed_name: signedName } })
      setOpen(false)
      setAnswers({})
      setSignedName('')
      await onSubmitted()
    } catch (requestError) {
      setFormError(requestError instanceof Error ? requestError.message : 'Unable to submit form')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="portal-form-entry">
      <article>
        <div><strong>{template.name}</strong><p>{latest ? `${latest.status.replace('_', ' ')} · Submitted ${new Date(latest.submitted_at).toLocaleDateString()}${expired ? ' · Expired' : ''}` : template.required_before_booking ? 'Required before applicable bookings' : 'Available from your studio'}</p></div>
        <div className="portal-form-actions">
          <span className={`customer-status ${latest?.status === 'review_required' ? 'pending_review' : latest && !expired ? 'confirmed' : ''}`}>{expired ? 'Expired' : latest?.status.replace('_', ' ') ?? 'Not submitted'}</span>
          {canSubmit && !open && <button type="button" className="customer-secondary" onClick={() => setOpen(true)}>{latest ? 'Submit again' : 'Complete form'}</button>}
        </div>
      </article>
      {open && <form className="intake-card" onSubmit={submit}>
        <h3>{template.name}</h3>
        <p>{template.body}</p>
        {template.questions.map((question) => <fieldset key={question.key}><legend>{question.label}{question.required ? ' *' : ''}</legend>{question.type === 'boolean' ? <div className="boolean-options"><label><input required={question.required} type="radio" name={`portal-${template.id}-${question.key}`} checked={answers[question.key] === true} onChange={() => setAnswers({ ...answers, [question.key]: true })} /> Yes</label><label><input required={question.required} type="radio" name={`portal-${template.id}-${question.key}`} checked={answers[question.key] === false} onChange={() => setAnswers({ ...answers, [question.key]: false })} /> No</label></div> : <textarea required={question.required} value={String(answers[question.key] ?? '')} onChange={(event) => setAnswers({ ...answers, [question.key]: event.target.value })} />}</fieldset>)}
        {template.requires_signature && <label>Signature<input required value={signedName} onChange={(event) => setSignedName(event.target.value)} placeholder="Type your full legal name" /></label>}
        {formError && <p className="customer-error">{formError}</p>}
        <div className="customer-actions"><button type="button" className="customer-secondary" onClick={() => setOpen(false)}>Cancel</button><button className="customer-primary" disabled={submitting}>{submitting ? 'Submitting…' : 'Submit form'}</button></div>
      </form>}
    </div>
  )
}

const clientSuggestions = [
  'How many credits do I have?',
  'When is my next visit?',
  'Book me a session this Friday afternoon',
  'Do I have any forms to complete?',
]

export function ClientPortalPage({ apiContext }: { apiContext: ApiContext }) {
  const [profile, setProfile] = useState<ClientPortalProfile | null>(null)
  const [appointments, setAppointments] = useState<Appointment[]>([])
  const [forms, setForms] = useState<ClientPortalForms | null>(null)
  const [checkoutLocation, setCheckoutLocation] = useState('')
  const [documents, setDocuments] = useState<ClientDocument[]>([])
  const [documentError, setDocumentError] = useState('')

  useEffect(() => {
    apiRequest<ClientDocument[]>('/api/v1/client-portal/documents', apiContext).then(setDocuments).catch(() => setDocuments([]))
  }, [apiContext])

  async function downloadDocument(document: ClientDocument) {
    try {
      setDocumentError('')
      const url = URL.createObjectURL(await apiDownload(`/api/v1/client-portal/documents/${document.id}/file`, apiContext))
      const link = window.document.createElement('a')
      link.href = url
      link.download = document.filename
      link.click()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (requestError) {
      setDocumentError(requestError instanceof Error ? requestError.message : 'Download failed')
    }
  }
  const [commerce, setCommerce] = useState<ClientPortalCommerce | null>(null)
  const [invoices, setInvoices] = useState<ClientPortalInvoice[]>([])
  const [session, setSession] = useState<SessionDetails | null>(null)
  const [studio, setStudio] = useState<PublicStudio | null>(null)
  const [view, setView] = useState<'visits' | 'membership' | 'forms' | 'billing'>('visits')
  const [catalog, setCatalog] = useState<ClientPortalCatalog | null>(null)
  const [checkout, setCheckout] = useState<{ kind: 'membership' | 'package' | 'invoice'; id: string; name: string; amountCents: number; key: string } | null>(null)
  const [checkoutError, setCheckoutError] = useState('')
  const [paying, setPaying] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [assistantOpen, setAssistantOpen] = useState(false)

  const load = useCallback(async (quiet = false) => {
    if (!quiet) setLoading(true)
    setError('')
    try {
      const nextSession = await apiRequest<SessionDetails>('/api/v1/session', apiContext)
      const [nextProfile, nextAppointments, nextForms, nextCommerce, nextInvoices, nextStudio] = await Promise.all([
        apiRequest<ClientPortalProfile>('/api/v1/client-portal/profile', apiContext),
        apiRequest<Appointment[]>('/api/v1/client-portal/appointments', apiContext),
        apiRequest<ClientPortalForms>('/api/v1/client-portal/forms', apiContext),
        apiRequest<ClientPortalCommerce>('/api/v1/client-portal/commerce', apiContext),
        apiRequest<ClientPortalInvoice[]>('/api/v1/client-portal/invoices', apiContext),
        publicApiRequest<PublicStudio>(`/api/public/v1/${nextSession.organization_slug}`),
      ])
      setCatalog(await apiRequest<ClientPortalCatalog>('/api/v1/client-portal/catalog', apiContext).catch(() => null))
      setProfile(nextProfile)
      setAppointments(nextAppointments)
      setForms(nextForms)
      setCommerce(nextCommerce)
      setInvoices(nextInvoices)
      setSession(nextSession)
      setStudio(nextStudio)
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Unable to load client portal')
    } finally {
      setLoading(false)
    }
  }, [apiContext])

  useEffect(() => { void load() }, [load])

  const startCheckout = (item: { kind: 'membership' | 'package' | 'invoice'; id: string; name: string; amountCents: number }) => {
    setNotice('')
    setCheckoutError('')
    setCheckout({ ...item, key: crypto.randomUUID() })
  }

  const submitCheckout = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!checkout) return
    const form = new FormData(event.currentTarget)
    setPaying(true)
    setCheckoutError('')
    try {
      const card = readDemoCard(form)
      if (checkout.kind === 'invoice') {
        await apiRequest(`/api/v1/client-portal/invoices/${checkout.id}/payments`, apiContext, { method: 'POST', body: { idempotency_key: checkout.key, card } })
      } else {
        const agreementId = String(form.get('agreement_template_id') ?? '')
        if (agreementId) {
          await apiRequest('/api/v1/client-portal/forms', apiContext, { method: 'POST', body: { template_id: agreementId, responses: {}, signed_name: form.get('agreement_signature') } })
        }
        await apiRequest('/api/v1/client-portal/purchases', apiContext, {
          method: 'POST',
          body: { location_id: form.get('location_id'), item_type: checkout.kind, item_id: checkout.id, idempotency_key: checkout.key, card },
        })
      }
      setNotice(`Payment approved: ${checkout.name}. It's now on your account.`)
      setCheckout(null)
      await load(true)
    } catch (requestError) {
      setCheckoutError(requestError instanceof Error ? requestError.message : 'The payment did not go through')
    } finally {
      setPaying(false)
    }
  }

  const cancelAppointment = async (appointmentId: string) => {
    setError('')
    try {
      await apiRequest(`/api/v1/client-portal/appointments/${appointmentId}/cancel`, apiContext, { method: 'POST' })
      await load()
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Unable to cancel appointment')
    }
  }

  if (loading) return <CustomerState title="Loading your portal" message="Securing your visits, credits, forms, and billing history." />
  if (!profile || !forms || !commerce || !session || !studio) return <CustomerState title="Portal unavailable" message={error || 'Your account could not be linked to a client profile.'} />

  const now = Date.now()
  const upcoming = appointments.filter((appointment) => new Date(appointment.starts_at).getTime() >= now && !['canceled', 'late_canceled'].includes(appointment.status)).reverse()
  const history = appointments.filter((appointment) => !upcoming.some((item) => item.id === appointment.id))
  const activeMemberships = commerce.memberships.filter((membership) => membership.status === 'active')
  const planName = (id: string) => commerce.membership_plans.find((plan) => plan.id === id)?.name ?? 'Care plan'
  const packageName = (id: string) => commerce.package_offers.find((offer) => offer.id === id)?.name ?? 'Visit package'
  const onlinePayments = catalog?.card_payments === 'demo'
  const openAssistantCheckout = (action: AssistantAction) => {
    if (action.tool !== 'start_purchase' || !catalog) return
    const itemId = String(action.arguments?.item_id ?? '')
    const plan = action.arguments?.item_type === 'membership' ? catalog.membership_plans.find((item) => item.id === itemId) : undefined
    const offer = action.arguments?.item_type === 'package' ? catalog.package_offers.find((item) => item.id === itemId) : undefined
    const item = plan ?? offer
    if (!item) return
    setView('membership')
    setAssistantOpen(false)
    startCheckout({ kind: plan ? 'membership' : 'package', id: item.id, name: item.name, amountCents: item.price_cents })
  }
  const shopPanel = <section className="customer-panel portal-shop"><div className="portal-panel-heading"><div><span>Buy online</span><h2>Memberships and packages</h2></div></div>{!onlinePayments ? <p className="customer-empty">Ask the front desk to purchase a membership or package.</p> : catalog && (catalog.membership_plans.length || catalog.package_offers.length) ? <div className="portal-list compact">{catalog.membership_plans.map((plan) => <article key={plan.id}><div><strong>{plan.name}</strong><p>{money(plan.price_cents)} · {plan.billing_interval} · {plan.included_credits} credits</p></div><button className="customer-secondary" onClick={() => startCheckout({ kind: 'membership', id: plan.id, name: plan.name, amountCents: plan.price_cents })}>Buy</button></article>)}{catalog.package_offers.map((offer) => <article key={offer.id}><div><strong>{offer.name}</strong><p>{money(offer.price_cents)} · {offer.included_credits} credits · valid {offer.valid_for_days} days</p></div><button className="customer-secondary" onClick={() => startCheckout({ kind: 'package', id: offer.id, name: offer.name, amountCents: offer.price_cents })}>Buy</button></article>)}</div> : <p className="customer-empty">Nothing is available to buy online right now.</p>}</section>
  const defaultCheckoutLocation = profile.home_location_id && studio.locations.some((location) => location.id === profile.home_location_id) ? profile.home_location_id : studio.locations[0]?.id ?? ''
  const portalAgreement = checkout && checkout.kind !== 'invoice' ? pickPurchaseAgreement(forms?.templates ?? [], checkoutLocation || defaultCheckoutLocation) : undefined
  const agreementSigned = portalAgreement !== undefined && (forms?.submissions ?? []).some((submission) => submission.template_id === portalAgreement.id && submission.template_version === portalAgreement.version && submission.signed_at && (!submission.expires_at || new Date(submission.expires_at) > new Date()))
  const checkoutPanel = checkout && <form className="intake-card portal-checkout" onSubmit={(event) => void submitCheckout(event)}><h3>{checkout.kind === 'invoice' ? `Pay invoice ${checkout.name}` : `Buy ${checkout.name}`}</h3><p>Total {money(checkout.amountCents)}</p>{checkout.kind !== 'invoice' && <label>Studio location<select name="location_id" defaultValue={checkoutLocation || defaultCheckoutLocation} onChange={(event) => setCheckoutLocation(event.target.value)} required>{studio.locations.map((location) => <option key={location.id} value={location.id}>{location.name}</option>)}</select></label>}{portalAgreement && !agreementSigned && <div className="agreement-box"><strong>{portalAgreement.name}</strong><p>{portalAgreement.body}</p><input type="hidden" name="agreement_template_id" value={portalAgreement.id} /><label>Sign by typing your full name<input name="agreement_signature" required autoComplete="off" /></label></div>}<DemoCardFields />{checkoutError && <p className="customer-error">{checkoutError}</p>}<div className="customer-actions"><button type="button" className="customer-secondary" onClick={() => setCheckout(null)} disabled={paying}>Cancel</button><button className="customer-primary" disabled={paying}>{paying ? 'Processing…' : `Pay ${money(checkout.amountCents)}`}</button></div></form>
  const appointmentDateTime = (appointment: Appointment) => dateTime(
    appointment.starts_at,
    studio.locations.find((location) => location.id === appointment.location_id)?.timezone,
  )

  return (
    <div className="customer-app portal-app">
      <CustomerBrand studioName={session.organization_name} />
      <main className="customer-main portal-main">
        <section className="portal-welcome"><div><span>Patient portal</span><h1>Welcome back, {profile.first_name}.</h1><p>Manage your clinic visits, intake forms, care plan credits, and billing in one private place.</p></div><div className="portal-welcome-actions"><button type="button" className="customer-secondary" onClick={() => setAssistantOpen((value) => !value)} aria-expanded={assistantOpen}>Ask Auvora</button><Link className="customer-primary" to={`/book/${session.organization_slug}`}>Book a visit</Link></div></section>
        <nav className="portal-tabs" aria-label="Patient portal sections">{(['visits', 'membership', 'forms', 'billing'] as const).map((tab) => <button key={tab} className={view === tab ? 'active' : ''} onClick={() => setView(tab)}>{tab === 'membership' ? 'Care plan & credits' : tab}</button>)}</nav>
        {error && <div className="customer-error">{error}</div>}
        {notice && <div className="portal-notice" role="status">{notice}</div>}
        {checkoutPanel}

        {view === 'visits' && <div className="portal-grid"><section className="customer-panel"><div className="portal-panel-heading"><div><span>Upcoming</span><h2>Your next visits</h2></div><Link to={`/book/${session.organization_slug}`}>Book another</Link></div>{upcoming.length ? <div className="portal-list">{upcoming.map((appointment) => <article key={appointment.id}><div><strong>{appointmentDateTime(appointment)}</strong><p>{appointment.status.replace('_', ' ')} · Reference {appointment.id.slice(0, 8).toUpperCase()}</p></div>{['confirmed', 'held'].includes(appointment.status) && <button onClick={() => void cancelAppointment(appointment.id)}>Cancel</button>}</article>)}</div> : <p className="customer-empty">You have no upcoming visits.</p>}</section><section className="customer-panel"><div className="portal-panel-heading"><div><span>History</span><h2>Past activity</h2></div></div>{history.length ? <div className="portal-list compact">{history.map((appointment) => <article key={appointment.id}><div><strong>{appointmentDateTime(appointment)}</strong><p>{appointment.status.replace('_', ' ')}</p></div></article>)}</div> : <p className="customer-empty">Completed and canceled visits will appear here.</p>}</section></div>}

        {view === 'membership' && <div className="portal-grid"><section className="customer-panel"><div className="portal-panel-heading"><div><span>Membership</span><h2>Active plans</h2></div></div>{activeMemberships.length ? <div className="portal-list">{activeMemberships.map((membership) => <article key={membership.id}><div><strong>{planName(membership.plan_id)}</strong><p>Active · Renews {membership.renews_on ? new Date(`${membership.renews_on}T12:00:00`).toLocaleDateString() : 'by studio arrangement'}</p></div></article>)}</div> : <p className="customer-empty">No active membership.</p>}</section><section className="credit-panel"><span>Available recovery credits</span><strong>{commerce.balances.reduce((total, balance) => total + balance.balance, 0)}</strong><p>Across memberships and packages</p></section><section className="customer-panel"><div className="portal-panel-heading"><div><span>Packages</span><h2>Prepaid sessions</h2></div></div>{commerce.packages.length ? <div className="portal-list compact">{commerce.packages.map((item) => <article key={item.id}><div><strong>{packageName(item.package_offer_id)}</strong><p>{item.credits_granted} credits · Expires {new Date(item.expires_at).toLocaleDateString()}</p></div></article>)}</div> : <p className="customer-empty">No packages on your account.</p>}</section>{shopPanel}</div>}

        {view === 'forms' && <section className="customer-panel"><div className="portal-panel-heading"><div><span>Safety and readiness</span><h2>Your forms</h2></div></div><div className="portal-list">{forms.templates.map((template) => <PortalFormRow key={template.id} template={template} latest={forms.submissions.find((submission) => submission.template_id === template.id)} apiContext={apiContext} onSubmitted={load} />)}</div></section>}
        {view === 'forms' && <section className="customer-panel"><div className="portal-panel-heading"><div><span>On file</span><h2>Your documents</h2></div></div>{documentError && <p className="customer-error">{documentError}</p>}{documents.length === 0 ? <p>No documents on file yet. Ask the front desk if you need a copy of something you signed.</p> : <ul className="portal-documents">{documents.map((document) => <li key={document.id}><div><strong>{document.filename}</strong><small>{new Date(document.created_at).toLocaleDateString()}{document.note ? ` · ${document.note}` : ''}</small></div><button type="button" className="customer-secondary" onClick={() => void downloadDocument(document)}>Download</button></li>)}</ul>}</section>}

        {view === 'billing' && <section className="customer-panel"><div className="portal-panel-heading"><div><span>Billing</span><h2>Invoices and payments</h2></div></div>{invoices.length ? <div className="portal-list invoice-list">{invoices.map((invoice) => <article key={invoice.id}><div><strong>{invoice.number}</strong><p>{new Date(invoice.created_at).toLocaleDateString()} · {invoice.lines.map((line) => line.description).join(', ')}</p></div><div className="invoice-total"><strong>{money(invoice.total_cents, invoice.currency)}</strong><span>{invoice.status.replace('_', ' ')}</span>{onlinePayments && invoice.status === 'open' && invoice.total_cents > invoice.amount_paid_cents && <button className="customer-secondary" onClick={() => startCheckout({ kind: 'invoice', id: invoice.id, name: invoice.number, amountCents: invoice.total_cents - invoice.amount_paid_cents })}>Pay now</button>}</div></article>)}</div> : <p className="customer-empty">No invoices are available yet.</p>}</section>}
      </main>
      <AskAuvoraPanel
        apiContext={apiContext}
        role="client"
        open={assistantOpen}
        onClose={() => setAssistantOpen(false)}
        onDataChanged={() => void load(true)}
        endpoint="/api/v1/client-portal/assistant"
        intro="Ask about your visits, credits, membership, forms, or invoices, or ask me to book or cancel a session."
        confirmNote="Bookings and cancellations wait for you to click Confirm. I can only see your own account."
        customSuggestions={clientSuggestions}
        placeholder="Ask Auvora about your visits and credits"
        onActionConfirmed={openAssistantCheckout}
      />
    </div>
  )
}
