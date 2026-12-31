import { type FormEvent, useCallback, useEffect, useMemo, useState } from 'react'
import { StripeCardCollector } from './StripeCardCollector'
import { DemoCardFields } from './DemoCardFields'
import { readDemoCard } from './demoCard'
import { formatStudioDate, formatStudioDateTime, formatStudioTime, studioDateKey } from './time'
import {
  apiDownload,
  apiRequest,
  type ClientDocument,
  type DocumentCategory,
  pickPurchaseAgreement,
  type ApiContext,
  type InvoiceItemType,
  type ProductCategory,
  type Appointment,
  type AppointmentStatus,
  type Availability,
  type Client,
  type Team,
  type TeamMember,
  type ClientCommerce,
  type ClientMembershipStatus,
  type ClientSafety,
  type ClientStatus,
  type CommerceCatalog,
  type Eligibility,
  type FormResponseValue,
  type FormSubmission,
  type FormTemplate,
  type Invoice,
  type Location,
  type MembershipPlan,
  type Modality,
  type OrganizationRole,
  type PackageOffer,
  type PaymentProvider,
  type PaymentSettings,
  type Resource,
  type ResourceKind,
  type ResourceStatus,
  type ResourceTask,
  type ResourceTaskPriority,
  type ResourceTaskStatus,
  type ResourceTaskType,
  type Service,
} from './api'

interface PageProps {
  apiContext: ApiContext
}

const resourceStatuses: ResourceStatus[] = ['available', 'maintenance', 'out_of_service']
const resourceKinds: ResourceKind[] = ['room', 'equipment', 'station']
const resourceTaskTypes: ResourceTaskType[] = ['turnaround', 'cleaning', 'sanitation', 'chemistry', 'inspection', 'maintenance', 'repair']
const resourceTaskPriorities: ResourceTaskPriority[] = ['routine', 'high', 'critical']

export function SalesPage({ apiContext, canManage }: PageProps & { canManage: boolean }) {
  const [catalog, setCatalog] = useState<CommerceCatalog | null>(null)
  const [modalities, setModalities] = useState<Modality[]>([])
  const [mode, setMode] = useState<'membership' | 'package' | 'product' | null>(null)
  const [locations, setLocations] = useState<Location[]>([])
  const [agreement, setAgreement] = useState<FormTemplate | undefined>(undefined)
  const [previousAgreement, setPreviousAgreement] = useState<FormTemplate | undefined>(undefined)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    try {
      setError('')
      const [nextCatalog, nextModalities, nextLocations] = await Promise.all([
        apiRequest<CommerceCatalog>(
          `/api/v1/commerce/catalog${canManage ? '?include_inactive=true' : ''}`,
          apiContext,
        ),
        apiRequest<Modality[]>('/api/v1/modalities', apiContext),
        apiRequest<Location[]>('/api/v1/locations', apiContext),
      ])
      setCatalog(nextCatalog)
      setModalities(nextModalities)
      setLocations(nextLocations)
      if (canManage) {
        const templates = await apiRequest<FormTemplate[]>('/api/v1/form-templates', apiContext)
        setAgreement(pickPurchaseAgreement(templates, ''))
        setPreviousAgreement(templates
          .filter((template) => template.kind === 'purchase_agreement' && template.location_id === null)
          .reduce<FormTemplate | undefined>((best, template) => (!best || template.version > best.version ? template : best), undefined))
      }
    } catch (requestError) {
      setError(errorMessage(requestError))
    }
  }, [apiContext, canManage])

  useEffect(() => { void load() }, [load])

  async function createOffer(event: FormEvent<HTMLFormElement>, offerType: 'membership' | 'package') {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const shared = {
      modality_id: form.get('modality_id') || null,
      name: form.get('name'),
      description: form.get('description'),
      price_cents: Math.round(Number(form.get('price')) * 100),
      included_credits: Number(form.get('included_credits')),
    }
    const body = offerType === 'membership'
      ? { ...shared, billing_interval: form.get('billing_interval') }
      : { ...shared, valid_for_days: Number(form.get('valid_for_days')) }
    try {
      setBusy(true)
      setError('')
      await apiRequest(
        offerType === 'membership' ? '/api/v1/membership-plans' : '/api/v1/package-offers',
        apiContext,
        { method: 'POST', body },
      )
      setMode(null)
      await load()
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  async function saveProduct(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    await run(() => apiRequest('/api/v1/product-offers', apiContext, {
      method: 'POST',
      body: {
        name: form.get('name'),
        description: form.get('description'),
        category: form.get('category'),
        price_cents: Math.round(Number(form.get('price')) * 100),
        taxable: form.get('taxable') === 'on',
      },
    }))
  }

  async function run(action: () => Promise<unknown>) {
    try {
      setBusy(true)
      setError('')
      await action()
      setMode(null)
      await load()
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  async function saveAgreement(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const body = { name: String(form.get('name')).trim(), body: String(form.get('body')).trim() }
    if (!body.name || !body.body) {
      setError('Add a title and the terms clients will sign.')
      return
    }
    const existing = agreement ?? previousAgreement
    await run(() => existing
      ? apiRequest(`/api/v1/form-templates/${existing.id}`, apiContext, { method: 'PATCH', body: { ...body, active: true } })
      : apiRequest('/api/v1/form-templates', apiContext, { method: 'POST', body: { ...body, kind: 'purchase_agreement', requires_signature: true } }))
  }

  async function saveTax(location: Location, percent: string) {
    const rate = Math.round(Number(percent) * 100)
    if (!Number.isFinite(rate) || rate < 0 || rate > 3000) { setError('Sales tax must be between 0% and 30%'); return }
    await run(() => apiRequest(`/api/v1/locations/${location.id}/sales-tax`, apiContext, { method: 'PATCH', body: { sales_tax_rate_bps: rate } }))
  }

  async function toggleOffer(offer: MembershipPlan | PackageOffer, offerType: 'membership' | 'package') {
    try {
      setBusy(true)
      setError('')
      const path = offerType === 'membership'
        ? `/api/v1/membership-plans/${offer.id}`
        : `/api/v1/package-offers/${offer.id}`
      await apiRequest(path, apiContext, { method: 'PATCH', body: { active: !offer.active } })
      await load()
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="page">
      <PageHeading eyebrow="Commerce catalog" title="Sales" description="Set up memberships, packages and products, then ring up sales from a client's profile with Checkout.">
        {canManage && <><button className="secondary-button" onClick={() => setMode(mode === 'product' ? null : 'product')}>New product</button><button className="secondary-button" onClick={() => setMode(mode === 'package' ? null : 'package')}>New package</button><button className="primary-button" onClick={() => setMode(mode === 'membership' ? null : 'membership')}>New membership</button></>}
      </PageHeading>
      {error && <InlineError message={error} onRetry={() => void load()} />}
      {mode === 'product' && (
        <form className="operation-form" onSubmit={(event) => void saveProduct(event)}>
          <Field label="Product name"><input name="name" required placeholder="Electrolyte water" /></Field>
          <Field label="Type"><select name="category" defaultValue="retail"><option value="retail">Retail product</option><option value="add_on">Add-on</option><option value="session">Single session</option></select></Field>
          <Field label="Price"><input name="price" type="number" min="0" step="0.01" required /></Field>
          <label className="field checkbox-field"><span>Charge sales tax</span><input name="taxable" type="checkbox" defaultChecked /></label>
          <Field label="Description" wide><textarea name="description" rows={2} /></Field>
          <div className="form-actions"><button className="primary-button" disabled={busy}>{busy ? 'Saving…' : 'Save product'}</button></div>
        </form>
      )}
      {mode && mode !== 'product' && (
        <form className="operation-form" onSubmit={(event) => void createOffer(event, mode)}>
          <Field label={`${humanize(mode)} name`}><input name="name" required /></Field>
          <Field label="Applies to"><select name="modality_id"><option value="">Universal credits</option>{modalities.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></Field>
          <Field label="Price"><input name="price" type="number" min="0" step="0.01" required /></Field>
          <Field label="Included credits"><input name="included_credits" type="number" min={mode === 'package' ? 1 : 0} required /></Field>
          {mode === 'membership' ? <Field label="Billing interval"><select name="billing_interval"><option value="monthly">Monthly</option><option value="annual">Annual</option></select></Field> : <Field label="Valid for days"><input name="valid_for_days" type="number" min="1" defaultValue="180" required /></Field>}
          <Field label="Description" wide><textarea name="description" rows={2} /></Field>
          <div className="form-actions"><button className="primary-button" disabled={busy}>{busy ? 'Saving…' : `Save ${mode}`}</button></div>
        </form>
      )}
      <section className="commerce-catalog-grid">
        <article className="panel commerce-panel">
          <div className="panel-heading"><div><span className="eyebrow">Recurring revenue</span><h2>Memberships</h2></div><strong>{catalog?.membership_plans.length ?? 0}</strong></div>
          {catalog?.membership_plans.map((plan) => <CommerceOfferRow key={plan.id} offer={plan} modality={modalities.find((item) => item.id === plan.modality_id)} busy={busy} canManage={canManage} onToggle={() => void toggleOffer(plan, 'membership')} detail={`${plan.included_credits} credits · ${humanize(plan.billing_interval)}`} />)}
          {catalog?.membership_plans.length === 0 && <EmptyCopy text="Create the first recurring membership offer." />}
        </article>
        <article className="panel commerce-panel">
          <div className="panel-heading"><div><span className="eyebrow">Prepaid visits</span><h2>Packages</h2></div><strong>{catalog?.package_offers.length ?? 0}</strong></div>
          {catalog?.package_offers.map((offer) => <CommerceOfferRow key={offer.id} offer={offer} modality={modalities.find((item) => item.id === offer.modality_id)} busy={busy} canManage={canManage} onToggle={() => void toggleOffer(offer, 'package')} detail={`${offer.included_credits} credits · ${offer.valid_for_days} days`} />)}
          {catalog?.package_offers.length === 0 && <EmptyCopy text="Create the first prepaid package offer." />}
        </article>
        <article className="panel commerce-panel">
          <div className="panel-heading"><div><span className="eyebrow">Retail, add-ons & single sessions</span><h2>Products</h2></div><strong>{catalog?.product_offers?.length ?? 0}</strong></div>
          {catalog?.product_offers?.map((product) => <div className="commerce-offer-row" key={product.id}><div><strong>{product.name}</strong><small>{productCategoryLabel(product.category)} · {formatMoney(product.price_cents)}{product.taxable ? ' · taxed' : ''}</small></div><div>{!product.active && <StatusPill status="inactive" />}{canManage && <button className="chip" disabled={busy} onClick={() => void run(() => apiRequest(`/api/v1/product-offers/${product.id}`, apiContext, { method: 'PATCH', body: { active: !product.active } }))}>{product.active ? 'Retire' : 'Restore'}</button>}</div></div>)}
          {(catalog?.product_offers?.length ?? 0) === 0 && <EmptyCopy text="Add retail items, add-ons or single sessions to sell at the desk." />}
        </article>
        {canManage && <article className="panel commerce-panel">
          <div className="panel-heading"><div><span className="eyebrow">Signed before memberships and packages</span><h2>Purchase agreement</h2></div>{agreement && <strong>v{agreement.version}</strong>}</div>
          <form className="agreement-editor" key={agreement ? `${agreement.id}:${agreement.version}` : 'new'} onSubmit={(event) => void saveAgreement(event)}>
            <Field label="Title" wide><input name="name" required maxLength={200} defaultValue={(agreement ?? previousAgreement)?.name ?? 'Membership & package agreement'} /></Field>
            <Field label="Terms the client signs" wide><textarea name="body" rows={8} required maxLength={10000} defaultValue={(agreement ?? previousAgreement)?.body ?? ''} placeholder="Auto-renewal, cancellation notice, credit expiry, late-cancel and no-show policy, refunds…" /></Field>
            <small>{agreement ? 'Saving creates a new version. Clients sign it again on their next membership or package purchase.' : 'No agreement yet. Once saved, clients must sign it before buying a membership or package.'}</small>
            <div className="form-actions">{agreement && <button type="button" className="secondary-button" disabled={busy} onClick={() => { if (window.confirm('Stop requiring a signed agreement at checkout?')) void run(() => apiRequest(`/api/v1/form-templates/${agreement.id}`, apiContext, { method: 'PATCH', body: { active: false } })) }}>Turn off</button>}<button className="primary-button" disabled={busy}>{busy ? 'Saving…' : agreement ? 'Save new version' : 'Save agreement'}</button></div>
          </form>
        </article>}
        {canManage && <article className="panel commerce-panel">
          <div className="panel-heading"><div><span className="eyebrow">Applied to taxed products</span><h2>Sales tax</h2></div></div>
          {locations.map((location) => <form className="commerce-offer-row" key={`${location.id}:${location.sales_tax_rate_bps ?? 0}`} onSubmit={(event) => { event.preventDefault(); void saveTax(location, String(new FormData(event.currentTarget).get('rate'))) }}><div><strong>{location.name}</strong><small>Currently {((location.sales_tax_rate_bps ?? 0) / 100).toFixed(2)}%</small></div><div><input aria-label={`${location.name} sales tax percent`} name="rate" type="number" min="0" max="30" step="0.01" defaultValue={((location.sales_tax_rate_bps ?? 0) / 100).toFixed(2)} style={{ width: 90 }} /><button className="chip" disabled={busy}>Save</button></div></form>)}
        </article>}
      </section>
      <div className="foundation-note commerce-note"><strong>Payment proof stays separate from access</strong><span>Use client checkout to create an invoice and collect cash, external tender, or a Stripe-ready payment. Manual enrollment and package issuance remain available for authorized promotions and migrations, but do not prove payment.</span></div>
    </div>
  )
}

function CommerceOfferRow({ offer, modality, detail, busy, canManage, onToggle }: { offer: MembershipPlan | PackageOffer; modality?: Modality; detail: string; busy: boolean; canManage: boolean; onToggle: () => void }) {
  return <div className="commerce-offer-row"><div><strong>{offer.name}</strong><span>{modality?.name ?? 'Universal'} · {detail}</span><small>{offer.description || 'No description'}</small></div><div><strong>{formatMoney(offer.price_cents)}</strong>{canManage ? <button className={offer.active ? 'chip active' : 'chip'} disabled={busy} onClick={onToggle}>{offer.active ? 'Active' : 'Inactive'}</button> : <StatusPill status={offer.active ? 'active' : 'inactive'} />}</div></div>
}

export function ClientsPage({ apiContext, sessionRole }: PageProps & { sessionRole?: OrganizationRole }) {
  const [clients, setClients] = useState<Client[]>([])
  const [locations, setLocations] = useState<Location[]>([])
  const [selectedId, setSelectedId] = useState('')
  const [query, setQuery] = useState('')
  const [showForm, setShowForm] = useState(false)
  const [editing, setEditing] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const load = useCallback(async (search = '') => {
    try {
      setError('')
      const suffix = search ? `?query=${encodeURIComponent(search)}` : ''
      const [nextClients, nextLocations] = await Promise.all([
        apiRequest<Client[]>(`/api/v1/clients${suffix}`, apiContext),
        apiRequest<Location[]>('/api/v1/locations', apiContext),
      ])
      setClients(nextClients)
      setLocations(nextLocations)
      setSelectedId((current) => current || nextClients[0]?.id || '')
    } catch (requestError) {
      setError(errorMessage(requestError))
    }
  }, [apiContext])

  useEffect(() => { void load() }, [load])

  const selected = clients.find((client) => client.id === selectedId) ?? null

  async function createClient(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    try {
      setBusy(true)
      setError('')
      const created = await apiRequest<Client>('/api/v1/clients', apiContext, {
        method: 'POST',
        body: {
          first_name: form.get('first_name'),
          last_name: form.get('last_name'),
          email: form.get('email'),
          phone: form.get('phone'),
          postal_code: form.get('postal_code') ?? '',
          city: form.get('city') ?? '',
          home_location_id: form.get('home_location_id') || null,
          notes: form.get('notes'),
        },
      })
      setShowForm(false)
      setQuery('')
      await load()
      setSelectedId(created.id)
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  async function saveDetails(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!selected) return
    const form = new FormData(event.currentTarget)
    try {
      setBusy(true)
      setError('')
      const updated = await apiRequest<Client>(`/api/v1/clients/${selected.id}`, apiContext, {
        method: 'PATCH',
        body: {
          first_name: form.get('first_name'),
          last_name: form.get('last_name'),
          email: form.get('email'),
          phone: form.get('phone'),
          postal_code: form.get('postal_code') ?? '',
          city: form.get('city') ?? '',
          date_of_birth: form.get('date_of_birth') || null,
          home_location_id: form.get('home_location_id') || null,
          notes: form.get('notes'),
        },
      })
      setClients((current) => current.map((client) => client.id === updated.id ? updated : client))
      setEditing(false)
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  async function updateStatus(status: ClientStatus) {
    if (!selected) return
    try {
      setBusy(true)
      const updated = await apiRequest<Client>(`/api/v1/clients/${selected.id}`, apiContext, {
        method: 'PATCH',
        body: { status },
      })
      setClients((current) => current.map((client) => client.id === updated.id ? updated : client))
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="page">
      <PageHeading eyebrow="Client operations" title="Clients" description="Manage secure client profiles, contact details, readiness notes, and account status.">
        <button className="primary-button" onClick={() => setShowForm((open) => !open)}>{showForm ? 'Close form' : 'Add client'}</button>
      </PageHeading>
      {error && <InlineError message={error} onRetry={() => void load(query)} />}
      {showForm && (
        <form className="operation-form" onSubmit={createClient}>
          <Field label="First name"><input name="first_name" required /></Field>
          <Field label="Last name"><input name="last_name" required /></Field>
          <Field label="Email"><input name="email" type="email" required /></Field>
          <Field label="Phone"><input name="phone" /></Field>
          <Field label="Zip code"><input name="postal_code" autoComplete="postal-code" /></Field>
          <Field label="City"><input name="city" /></Field>
          <Field label="Home location"><select name="home_location_id"><option value="">No home location</option>{locations.map((location) => <option key={location.id} value={location.id}>{location.name}</option>)}</select></Field>
          <Field label="Client notes" wide><textarea name="notes" rows={2} /></Field>
          <div className="form-actions"><button className="primary-button" disabled={busy}>{busy ? 'Saving…' : 'Save client'}</button></div>
        </form>
      )}
      <form className="filter-bar" onSubmit={(event) => { event.preventDefault(); void load(query) }}>
        <input aria-label="Search clients" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search name, email, or phone" />
        <button className="secondary-button">Search</button>
      </form>
      <section className="workspace-grid">
        <article className="panel list-panel">
          <div className="panel-heading"><div><span className="eyebrow">Directory</span><h2>{clients.length} clients</h2></div></div>
          {clients.length === 0 ? <EmptyCopy text="No clients match this search." /> : clients.map((client) => (
            <button className={client.id === selectedId ? 'record-row selected' : 'record-row'} key={client.id} onClick={() => { setSelectedId(client.id); setEditing(false) }}>
              <span className="record-avatar">{initials(client.first_name, client.last_name)}</span>
              <span><strong>{client.first_name} {client.last_name}</strong><small>{client.email}</small></span>
              <StatusPill status={client.status} />
            </button>
          ))}
        </article>
        <article className="panel detail-panel">
          {!selected ? <EmptyCopy text="Select a client to view their profile." /> : (
            <>
              <div className="detail-hero"><span className="record-avatar large">{initials(selected.first_name, selected.last_name)}</span><div><span className="eyebrow">Client profile</span><h2>{selected.first_name} {selected.last_name}</h2><p>{selected.email} · {selected.phone || 'No phone on file'}</p></div><button className="secondary-button" onClick={() => setEditing((open) => !open)}>{editing ? 'Cancel edit' : 'Edit details'}</button></div>
              {editing ? (
                <form className="operation-form" key={selected.id} onSubmit={saveDetails}>
                  <Field label="First name"><input name="first_name" required defaultValue={selected.first_name} /></Field>
                  <Field label="Last name"><input name="last_name" required defaultValue={selected.last_name} /></Field>
                  <Field label="Email"><input name="email" type="email" required defaultValue={selected.email} /></Field>
                  <Field label="Phone"><input name="phone" defaultValue={selected.phone} /></Field>
                  <Field label="Zip code"><input name="postal_code" defaultValue={selected.postal_code} autoComplete="postal-code" /></Field>
                  <Field label="City"><input name="city" defaultValue={selected.city} /></Field>
                  <Field label="Date of birth"><input name="date_of_birth" type="date" defaultValue={selected.date_of_birth ?? ''} /></Field>
                  <Field label="Home location"><select name="home_location_id" defaultValue={selected.home_location_id ?? ''}><option value="">No home location</option>{locations.map((location) => <option key={location.id} value={location.id}>{location.name}</option>)}</select></Field>
                  <Field label="Client notes" wide><textarea name="notes" rows={2} defaultValue={selected.notes} /></Field>
                  <div className="form-actions"><button className="primary-button" disabled={busy}>{busy ? 'Saving…' : 'Save changes'}</button></div>
                </form>
              ) : (
                <>
                  <div className="detail-grid">
                    <Detail label="Status" value={humanize(selected.status)} />
                    <Detail label="Home location" value={locations.find((location) => location.id === selected.home_location_id)?.name ?? 'Not assigned'} />
                    <Detail label="Date of birth" value={selected.date_of_birth ?? 'Not provided'} />
                    <Detail label="Client since" value={formatDate(selected.created_at)} />
                  </div>
                  <div className="notes-box"><span>Operational notes</span><p>{selected.notes || 'No client notes recorded.'}</p></div>
                </>
              )}
              <div className="status-actions"><span>Account status</span>{(['active', 'inactive', 'archived'] as ClientStatus[]).map((status) => <button key={status} className={selected.status === status ? 'chip active' : 'chip'} disabled={busy} onClick={() => void updateStatus(status)}>{humanize(status)}</button>)}</div>
              <ClientCommerceWorkspace apiContext={apiContext} client={selected} sessionRole={sessionRole} />
              <ClientSafetyWorkspace apiContext={apiContext} client={selected} />
              <ClientDocumentsWorkspace apiContext={apiContext} client={selected} />
            </>
          )}
        </article>
      </section>
    </div>
  )
}

function ClientCommerceWorkspace({ apiContext, client, sessionRole }: PageProps & { client: Client; sessionRole?: OrganizationRole }) {
  const [commerce, setCommerce] = useState<ClientCommerce | null>(null)
  const [catalog, setCatalog] = useState<CommerceCatalog | null>(null)
  const [invoices, setInvoices] = useState<Invoice[]>([])
  const [locations, setLocations] = useState<Location[]>([])
  const [modalities, setModalities] = useState<Modality[]>([])
  const [mode, setMode] = useState<'checkout' | 'membership' | 'package' | 'adjustment' | null>(null)
  const [tender, setTender] = useState<PaymentProvider>('cash')
  const [checkoutKey, setCheckoutKey] = useState('')
  const [cardPayment, setCardPayment] = useState<{ paymentId: string; clientSecret: string } | null>(null)
  const [demoCards, setDemoCards] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const canSell = sessionRole !== undefined && ['owner', 'manager', 'front_desk'].includes(sessionRole)
  const canAdjust = sessionRole !== undefined && ['owner', 'manager'].includes(sessionRole)
  const [notice, setNotice] = useState('')
  const [receiptFor, setReceiptFor] = useState('')
  const [agreements, setAgreements] = useState<FormTemplate[]>([])
  const canRefund = sessionRole !== undefined && ['owner', 'manager'].includes(sessionRole)

  const loadCommerce = useCallback(async () => {
    try {
      setError('')
      const [nextCommerce, nextCatalog, nextInvoices, nextLocations, nextModalities] = await Promise.all([
        apiRequest<ClientCommerce>(`/api/v1/clients/${client.id}/commerce`, apiContext),
        apiRequest<CommerceCatalog>('/api/v1/commerce/catalog', apiContext),
        apiRequest<Invoice[]>(`/api/v1/clients/${client.id}/invoices`, apiContext),
        apiRequest<Location[]>('/api/v1/locations', apiContext),
        apiRequest<Modality[]>('/api/v1/modalities', apiContext),
      ])
      setCommerce(nextCommerce)
      setCatalog(nextCatalog)
      setInvoices(nextInvoices)
      setLocations(nextLocations)
      setModalities(nextModalities)
    } catch (requestError) {
      setError(errorMessage(requestError))
    }
  }, [apiContext, client.id])

  useEffect(() => {
    setMode(null)
    setCheckoutKey('')
    void loadCommerce()
  }, [loadCommerce])

  useEffect(() => {
    apiRequest<FormTemplate[]>('/api/v1/form-templates', apiContext)
      .then((templates) => setAgreements(templates.filter((template) => template.kind === 'purchase_agreement' && template.active)))
      .catch(() => setAgreements([]))
  }, [apiContext])

  useEffect(() => {
    apiRequest<PaymentSettings>('/api/v1/settings/payments', apiContext)
      .then((settings) => setDemoCards(settings.demo_mode))
      .catch(() => setDemoCards(false))
  }, [apiContext])

  function openCheckout() {
    setTender('cash')
    setCheckoutKey(crypto.randomUUID())
    setMode(mode === 'checkout' ? null : 'checkout')
  }

  async function submitClientCommerce(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!mode) return
    const form = new FormData(event.currentTarget)
    if (mode === 'checkout') {
      const items = JSON.parse(String(form.get('cart') || '[]')) as { item_type: InvoiceItemType; item_id: string; quantity: number }[]
      if (items.length === 0) { setError('Add at least one item to the sale'); return }
      try {
        setBusy(true)
        setError('')
        const agreementId = String(form.get('agreement_template_id') ?? '')
        if (agreementId) {
          await apiRequest(`/api/v1/clients/${client.id}/form-submissions`, apiContext, { method: 'POST', body: { template_id: agreementId, responses: {}, signed_name: form.get('agreement_signature') } })
        }
        const demoCard = tender === 'stripe' && demoCards ? readDemoCard(form) : null
        if (demoCard) await apiRequest('/api/v1/payments/demo-card/check', apiContext, { method: 'POST', body: demoCard })
        const invoice = await apiRequest<Invoice>(
          `/api/v1/clients/${client.id}/sales`,
          apiContext,
          {
            method: 'POST',
            body: {
              location_id: form.get('location_id'),
              items,
              discount_cents: Number(form.get('discount_cents') || 0),
              discount_reason: form.get('discount_reason') ?? '',
              note: form.get('note'),
              idempotency_key: checkoutKey,
            },
          },
        )
        const completedInvoice = await apiRequest<Invoice>(
          `/api/v1/invoices/${invoice.id}/payments`,
          apiContext,
          {
            method: 'POST',
            body: {
              provider: tender,
              external_reference: tender === 'external' ? form.get('external_reference') : null,
              demo_card: demoCard,
              idempotency_key: `${checkoutKey}:payment`,
            },
          },
        )
        setMode(null)
        setCheckoutKey('')
        if (form.get('email_receipt') === 'on') {
          if (completedInvoice.status === 'paid') await emailReceipt(completedInvoice.id)
          else setReceiptFor(completedInvoice.id)
        }
        await loadCommerce()
        setInvoices((current) => [completedInvoice, ...current.filter((item) => item.id !== completedInvoice.id)])
        const pendingCard = completedInvoice.payments.find((payment) => payment.provider === 'stripe' && payment.status === 'pending' && payment.client_secret)
        if (pendingCard?.client_secret) setCardPayment({ paymentId: pendingCard.id, clientSecret: pendingCard.client_secret })
      } catch (requestError) {
        setError(errorMessage(requestError))
      } finally {
        setBusy(false)
      }
      return
    }
    let path: string
    let body: object
    if (mode === 'membership') {
      path = `/api/v1/clients/${client.id}/memberships`
      body = {
        plan_id: form.get('plan_id'),
        starts_on: form.get('starts_on'),
        renews_on: form.get('renews_on') || null,
      }
    } else if (mode === 'package') {
      path = `/api/v1/clients/${client.id}/packages`
      body = {
        package_offer_id: form.get('package_offer_id'),
        note: form.get('note'),
        reference_key: crypto.randomUUID(),
      }
    } else {
      path = `/api/v1/clients/${client.id}/credit-adjustments`
      body = {
        amount: Number(form.get('amount')),
        modality_id: form.get('modality_id') || null,
        reason: form.get('reason'),
        reference_key: crypto.randomUUID(),
      }
    }
    try {
      setBusy(true)
      setError('')
      const updated = await apiRequest<ClientCommerce>(path, apiContext, { method: 'POST', body })
      setCommerce(updated)
      setMode(null)
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  async function updateMembership(membershipId: string, membershipStatus: ClientMembershipStatus) {
    try {
      setBusy(true)
      setError('')
      const updated = await apiRequest<ClientCommerce>(
        `/api/v1/client-memberships/${membershipId}`,
        apiContext,
        {
          method: 'PATCH',
          body: {
            status: membershipStatus,
            reason: `Status changed to ${humanize(membershipStatus)} by studio staff`,
            ends_on: membershipStatus === 'canceled' ? todayKey() : null,
          },
        },
      )
      setCommerce(updated)
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  async function emailReceipt(invoiceId: string) {
    try {
      const receipt = await apiRequest<{ status: string; recipient: string | null; reason: string | null }>(`/api/v1/invoices/${invoiceId}/receipt`, apiContext, { method: 'POST' })
      setNotice(receipt.status === 'canceled' ? `Receipt not sent: ${receipt.reason ?? 'no email on file'}` : `Receipt queued for ${receipt.recipient ?? 'the client'}`)
    } catch (requestError) {
      setNotice(`Receipt not sent: ${errorMessage(requestError)}`)
    }
  }

  async function refundPayment(paymentId: string, amountCents: number) {
    const reason = window.prompt('Required refund reason')?.trim()
    if (!reason) return
    try {
      setBusy(true)
      setError('')
      await apiRequest<Invoice>(`/api/v1/payments/${paymentId}/refunds`, apiContext, {
        method: 'POST',
        body: {
          amount_cents: amountCents,
          reason,
          idempotency_key: crypto.randomUUID(),
        },
      })
      await loadCommerce()
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="commerce-workspace">
      <div className="safety-heading">
        <div><span className="eyebrow">Payments, memberships & credits</span><h3>Client wallet</h3></div>
        <div className="commerce-actions">{canAdjust && <button className="chip" onClick={() => setMode(mode === 'adjustment' ? null : 'adjustment')}>Adjust credits</button>}{canSell && <><button className="chip" onClick={() => setMode(mode === 'package' ? null : 'package')}>Manual package</button><button className="chip" onClick={() => setMode(mode === 'membership' ? null : 'membership')}>Manual enroll</button><button className="chip active" onClick={openCheckout}>Checkout</button></>}</div>
      </div>
      {error && <InlineError message={error} onRetry={() => void loadCommerce()} />}
      {notice && <div className="checkout-disclosure" role="status">{notice}</div>}
      {cardPayment && <StripeCardCollector apiContext={apiContext} paymentId={cardPayment.paymentId} clientSecret={cardPayment.clientSecret} onCancel={() => setCardPayment(null)} onComplete={(paidInvoice) => { setCardPayment(null); if (receiptFor === paidInvoice.id) { if (paidInvoice.status === 'paid') { setReceiptFor(''); void emailReceipt(paidInvoice.id) } else setNotice('The card is still processing. Use Email receipt on the invoice once it shows paid.') } setInvoices((current) => [paidInvoice, ...current.filter((item) => item.id !== paidInvoice.id)]); void loadCommerce() }} />}
      <div className="wallet-balances">
        {commerce?.balances.map((balance) => <article key={balance.modality_id ?? 'universal'}><span>{modalities.find((item) => item.id === balance.modality_id)?.name ?? 'Universal'}</span><strong>{balance.balance}</strong><small>available credits</small></article>)}
        {commerce?.balances.length === 0 && <EmptyCopy text="No credits have been issued to this client." />}
      </div>
      {mode && (
        <form className="safety-form commerce-client-form" onSubmit={submitClientCommerce}>
          {mode === 'checkout' && catalog && <CheckoutCart catalog={catalog} agreements={agreements} locations={locations} defaultLocationId={client.home_location_id ?? locations[0]?.id ?? ''} tender={tender} onTender={setTender} demoCards={demoCards} />}
          {mode === 'membership' && <><Field label="Membership"><select name="plan_id" required>{catalog?.membership_plans.map((plan) => <option key={plan.id} value={plan.id}>{plan.name} · {plan.included_credits} credits</option>)}</select></Field><Field label="Starts on"><input name="starts_on" type="date" defaultValue={todayKey()} required /></Field><Field label="Renews on"><input name="renews_on" type="date" /></Field><div className="checkout-disclosure">Manual enrollment records an offline entitlement and does not verify or collect payment. Use Checkout for paid sales.</div></>}
          {mode === 'package' && <><Field label="Package"><select name="package_offer_id" required>{catalog?.package_offers.map((offer) => <option key={offer.id} value={offer.id}>{offer.name} · {offer.included_credits} credits</option>)}</select></Field><Field label="Issuance note" wide><input name="note" required placeholder="Payment or promotion reference" /></Field><div className="checkout-disclosure">Manual package issuance records an offline entitlement and does not verify or collect payment. Use Checkout for paid sales.</div></>}
          {mode === 'adjustment' && <><Field label="Credit amount"><input name="amount" type="number" min="-10000" max="10000" required /></Field><Field label="Wallet"><select name="modality_id"><option value="">Universal</option>{modalities.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></Field><Field label="Required reason" wide><input name="reason" required placeholder="Explain why this manual adjustment is necessary" /></Field></>}
          <div className="form-actions"><button className="primary-button" disabled={busy}>{busy ? 'Saving…' : 'Save'}</button></div>
        </form>
      )}
      <div className="transaction-list">
        <div className="subsection-heading"><span>Invoices & payments</span><small>Authoritative transaction history</small></div>
        {invoices.map((invoice) => <article className="transaction-record" key={invoice.id}>
          <div className="transaction-summary"><div><strong>{invoice.number}</strong><small>{invoice.lines.map((line) => line.description).join(', ')} · {formatDate(invoice.created_at)}</small></div><div><strong>{formatMoney(invoice.total_cents)}</strong><StatusPill status={invoice.status} /></div></div>
          <div className="transaction-details"><span>Subtotal {formatMoney(invoice.subtotal_cents)}</span>{invoice.discount_cents ? <span>Discount -{formatMoney(invoice.discount_cents)}</span> : null}<span>Tax {formatMoney(invoice.tax_cents)}</span><span>Paid {formatMoney(invoice.amount_paid_cents)}</span><span>Refunded {formatMoney(invoice.amount_refunded_cents)}</span>{canSell && invoice.amount_paid_cents > 0 && <button type="button" className="chip" disabled={busy} onClick={() => void emailReceipt(invoice.id)}>Email receipt</button>}</div>
          {invoice.payments.map((payment) => <div className="payment-row" key={payment.id}><div><strong>{humanize(payment.provider)} payment</strong><small>{payment.provider_payment_id ?? 'Provider reference pending'}{payment.failure_message ? ` · ${payment.failure_message}` : ''}</small>{payment.client_secret && payment.status === 'pending' && <button type="button" className="chip" onClick={() => setCardPayment({ paymentId: payment.id, clientSecret: payment.client_secret ?? '' })}>Collect card</button>}</div><div><StatusPill status={payment.status} />{canRefund && payment.status === 'succeeded' && !invoice.refunds.some((refund) => refund.payment_id === payment.id && ['pending', 'succeeded'].includes(refund.status)) && <button className="chip" disabled={busy} onClick={() => void refundPayment(payment.id, payment.amount_cents)}>Refund</button>}</div></div>)}
          {invoice.refunds.map((refund) => <div className="refund-row" key={refund.id}><div><strong>Refund · {formatMoney(refund.amount_cents)}</strong><small>{refund.reason}{refund.failure_message ? ` · ${refund.failure_message}` : ''}</small></div><StatusPill status={refund.status} /></div>)}
        </article>)}
        {invoices.length === 0 && <EmptyCopy text="No invoices have been created for this client." />}
      </div>
      <div className="commerce-client-grid">
        <div>
          <div className="subsection-heading"><span>Memberships</span><small>Current and historical</small></div>
          {commerce?.memberships.map((membership) => {
            const plan = catalog?.membership_plans.find((item) => item.id === membership.plan_id)
            const nextStatus = membership.status === 'active' ? 'paused' : membership.status === 'paused' ? 'active' : null
            return <article className="commerce-record" key={membership.id}><div><strong>{plan?.name ?? 'Membership'}</strong><small>Started {membership.starts_on}{membership.renews_on ? ` · Renews ${membership.renews_on}` : ''}</small><span>{membership.status_reason}</span></div><div><StatusPill status={membership.status} />{canSell && nextStatus && <button className="chip" disabled={busy} onClick={() => void updateMembership(membership.id, nextStatus)}>{nextStatus === 'active' ? 'Resume' : 'Pause'}</button>}{canSell && !['canceled', 'expired'].includes(membership.status) && <button className="chip" disabled={busy} onClick={() => void updateMembership(membership.id, 'canceled')}>Cancel</button>}</div></article>
          })}
          {commerce?.memberships.length === 0 && <EmptyCopy text="No memberships have been assigned." />}
        </div>
        <div>
          <div className="subsection-heading"><span>Packages</span><small>Expiration is tracked separately</small></div>
          {commerce?.packages.map((clientPackage) => {
            const offer = catalog?.package_offers.find((item) => item.id === clientPackage.package_offer_id)
            return <article className="commerce-record" key={clientPackage.id}><div><strong>{offer?.name ?? 'Package'}</strong><small>{clientPackage.credits_granted} credits · Expires {formatDate(clientPackage.expires_at)}</small><span>{clientPackage.note}</span></div></article>
          })}
          {commerce?.packages.length === 0 && <EmptyCopy text="No packages have been issued." />}
        </div>
      </div>
      <div className="ledger-list">
        <div className="subsection-heading"><span>Credit ledger</span><small>Append-only balance history</small></div>
        {commerce?.credit_entries.slice(0, 8).map((entry) => <div className="ledger-row" key={entry.id}><span className={entry.amount > 0 ? 'credit-positive' : 'credit-negative'}>{entry.amount > 0 ? '+' : ''}{entry.amount}</span><div><strong>{humanize(entry.entry_type)}</strong><small>{entry.reason}</small></div><time>{formatDate(entry.created_at)}</time></div>)}
        {commerce?.credit_entries.length === 0 && <EmptyCopy text="The ledger has no entries." />}
      </div>
    </section>
  )
}


function productCategoryLabel(category: ProductCategory) {
  return category === 'add_on' ? 'Add-on' : category === 'session' ? 'Single session' : 'Retail'
}

type CartLine = { key: string; item_type: InvoiceItemType; item_id: string; name: string; unit_cents: number; taxable: boolean; quantity: number }

function CheckoutCart({ catalog, agreements, locations, defaultLocationId, tender, onTender, demoCards }: { catalog: CommerceCatalog; agreements: FormTemplate[]; locations: Location[]; defaultLocationId: string; tender: PaymentProvider; onTender: (value: PaymentProvider) => void; demoCards: boolean }) {
  const [cart, setCart] = useState<CartLine[]>([])
  const [picked, setPicked] = useState('')
  const [locationId, setLocationId] = useState(defaultLocationId)
  const [discountKind, setDiscountKind] = useState<'amount' | 'percent'>('amount')
  const [discountValue, setDiscountValue] = useState('')
  const options = useMemo(() => {
    const entries: CartLine[] = [
      ...catalog.membership_plans.map((plan) => ({ key: `membership:${plan.id}`, item_type: 'membership' as const, item_id: plan.id, name: plan.name, unit_cents: plan.price_cents, taxable: false, quantity: 1 })),
      ...catalog.package_offers.map((offer) => ({ key: `package:${offer.id}`, item_type: 'package' as const, item_id: offer.id, name: offer.name, unit_cents: offer.price_cents, taxable: false, quantity: 1 })),
      ...(catalog.product_offers ?? []).map((product) => ({ key: `product:${product.id}`, item_type: 'product' as const, item_id: product.id, name: product.name, unit_cents: product.price_cents, taxable: product.taxable, quantity: 1 })),
    ]
    return new Map(entries.map((entry) => [entry.key, entry]))
  }, [catalog])
  const subtotal = cart.reduce((sum, line) => sum + line.unit_cents * line.quantity, 0)
  const rawDiscount = discountKind === 'percent' ? Math.round(subtotal * Math.min(Number(discountValue) || 0, 100) / 100) : Math.round((Number(discountValue) || 0) * 100)
  const discount = Math.max(0, Math.min(rawDiscount, subtotal))
  const taxable = cart.filter((line) => line.taxable).reduce((sum, line) => sum + line.unit_cents * line.quantity, 0)
  const rate = locations.find((location) => location.id === locationId)?.sales_tax_rate_bps ?? 0
  const taxableAfterDiscount = taxable - (subtotal ? Math.floor(discount * taxable / subtotal) : 0)
  const tax = Math.floor((taxableAfterDiscount * rate + 5000) / 10000)
  const needsAgreement = cart.some((line) => line.item_type !== 'product')
  const agreement = needsAgreement ? pickPurchaseAgreement(agreements, locationId) : undefined

  function addItem() {
    const option = options.get(picked)
    if (!option) return
    setCart((current) => {
      const existing = current.find((line) => line.key === option.key)
      if (existing && option.item_type === 'product') return current.map((line) => line.key === option.key ? { ...line, quantity: Math.min(line.quantity + 1, 99) } : line)
      if (existing) return current
      return [...current, option]
    })
  }

  function setQuantity(key: string, quantity: number) {
    setCart((current) => quantity <= 0 ? current.filter((line) => line.key !== key) : current.map((line) => line.key === key ? { ...line, quantity: Math.min(quantity, 99) } : line))
  }

  return <>
    <Field label="Add item" wide><div className="cart-picker"><select value={picked} onChange={(event) => setPicked(event.target.value)} aria-label="Item to add"><option value="">Choose an item…</option><optgroup label="Memberships">{catalog.membership_plans.map((plan) => <option key={plan.id} value={`membership:${plan.id}`}>{plan.name} · {formatMoney(plan.price_cents)}</option>)}</optgroup><optgroup label="Packages">{catalog.package_offers.map((offer) => <option key={offer.id} value={`package:${offer.id}`}>{offer.name} · {formatMoney(offer.price_cents)}</option>)}</optgroup><optgroup label="Products">{(catalog.product_offers ?? []).map((product) => <option key={product.id} value={`product:${product.id}`}>{product.name} · {formatMoney(product.price_cents)}</option>)}</optgroup></select><button type="button" className="chip active" onClick={addItem} disabled={!picked}>Add</button></div></Field>
    <div className="cart-lines wide">
      {cart.length === 0 && <EmptyCopy text="Add memberships, packages or products to this sale." />}
      {cart.map((line) => <div className="cart-line" key={line.key}><span>{line.name}</span>{line.item_type === 'product' ? <input aria-label={`${line.name} quantity`} type="number" min="0" max="99" value={line.quantity} onChange={(event) => setQuantity(line.key, Number(event.target.value))} /> : <span>1</span>}<strong>{formatMoney(line.unit_cents * line.quantity)}</strong><button type="button" className="chip" onClick={() => setQuantity(line.key, 0)}>Remove</button></div>)}
    </div>
    <input type="hidden" name="cart" value={JSON.stringify(cart.map((line) => ({ item_type: line.item_type, item_id: line.item_id, quantity: line.quantity })))} />
    <input type="hidden" name="discount_cents" value={discount} />
    <Field label="Location"><select name="location_id" value={locationId} onChange={(event) => setLocationId(event.target.value)} required>{locations.map((location) => <option key={location.id} value={location.id}>{location.name}</option>)}</select></Field>
    <Field label="Payment method"><select name="provider" value={tender} onChange={(event) => onTender(event.target.value as PaymentProvider)}><option value="cash">Cash</option><option value="external">External terminal</option><option value="stripe">{demoCards ? 'Card (demo)' : 'Stripe card'}</option></select></Field>
    <Field label="Discount"><div className="cart-picker"><select aria-label="Discount type" value={discountKind} onChange={(event) => setDiscountKind(event.target.value as 'amount' | 'percent')}><option value="amount">$ off</option><option value="percent">% off</option></select><input aria-label="Discount value" type="number" min="0" step="0.01" value={discountValue} onChange={(event) => setDiscountValue(event.target.value)} placeholder="0" /></div></Field>
    {discount > 0 && <Field label="Discount reason"><input name="discount_reason" required placeholder="e.g. Loyalty 10%" /></Field>}
    {tender === 'external' && <Field label="External reference" wide><input name="external_reference" required placeholder="Terminal receipt or transaction ID" /></Field>}
    {tender === 'stripe' && demoCards && <DemoCardFields />}
    <Field label="Invoice note" wide><input name="note" placeholder="Optional transaction note" /></Field>
    {agreement && <div className="agreement-box wide"><strong>{agreement.name}</strong><p>{agreement.body}</p><input type="hidden" name="agreement_template_id" value={agreement.id} /><Field label="Client signature (type full name)" wide><input name="agreement_signature" required autoComplete="off" /></Field></div>}
    <label className="field checkbox-field"><span>Email receipt</span><input name="email_receipt" type="checkbox" defaultChecked /></label>
    <div className="cart-totals wide"><span>Subtotal {formatMoney(subtotal)}</span>{discount > 0 && <span>Discount -{formatMoney(discount)}</span>}<span>Sales tax {formatMoney(tax)}{rate ? ` (${(rate / 100).toFixed(2)}%)` : ''}</span><strong>Total {formatMoney(subtotal - discount + tax)}</strong></div>
    <div className="checkout-disclosure">Cash and external payments complete immediately. Card payments issue access only after the card is confirmed. Sales tax applies to products marked taxed.</div>
  </>
}

const DOCUMENT_CATEGORIES: [DocumentCategory, string][] = [['waiver', 'Waiver'], ['agreement', 'Agreement'], ['medical_clearance', 'Medical clearance'], ['identification', 'ID'], ['other', 'Other']]
const DOCUMENT_TYPES: Record<string, string> = { pdf: 'application/pdf', png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', webp: 'image/webp', heic: 'image/heic' }

function readBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result).split(',', 2)[1] ?? '')
    reader.onerror = () => reject(new Error('Could not read the file'))
    reader.readAsDataURL(file)
  })
}

function ClientDocumentsWorkspace({ apiContext, client }: PageProps & { client: Client }) {
  const [documents, setDocuments] = useState<ClientDocument[]>([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    try {
      setError('')
      setDocuments(await apiRequest<ClientDocument[]>(`/api/v1/clients/${client.id}/documents`, apiContext))
    } catch (requestError) {
      setError(errorMessage(requestError))
    }
  }, [apiContext, client.id])

  useEffect(() => { void load() }, [load])

  async function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const formElement = event.currentTarget
    const form = new FormData(formElement)
    const file = form.get('file')
    if (!(file instanceof File) || file.size === 0) { setError('Choose a file to upload'); return }
    if (file.size > 10 * 1024 * 1024) { setError('Files can be up to 10 MB'); return }
    const extension = file.name.split('.').pop()?.toLowerCase() ?? ''
    try {
      setBusy(true)
      setError('')
      await apiRequest(`/api/v1/clients/${client.id}/documents`, apiContext, {
        method: 'POST',
        body: { filename: file.name, content_type: file.type || DOCUMENT_TYPES[extension] || 'application/octet-stream', category: form.get('category'), note: form.get('note') ?? '', content_base64: await readBase64(file) },
      })
      formElement.reset()
      await load()
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  async function download(document: ClientDocument) {
    try {
      const url = URL.createObjectURL(await apiDownload(`/api/v1/client-documents/${document.id}/file`, apiContext))
      const link = window.document.createElement('a')
      link.href = url
      link.download = document.filename
      link.click()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (requestError) {
      setError(errorMessage(requestError))
    }
  }

  async function remove(document: ClientDocument) {
    if (!window.confirm(`Remove ${document.filename} from this client's profile?`)) return
    try {
      setBusy(true)
      await apiRequest(`/api/v1/client-documents/${document.id}`, apiContext, { method: 'DELETE' })
      await load()
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  return (
    <article className="panel commerce-panel">
      <div className="panel-heading"><div><span className="eyebrow">Paper waivers, agreements & files</span><h2>Documents</h2></div><strong>{documents.length}</strong></div>
      {error && <InlineError message={error} onRetry={() => void load()} />}
      <form className="operation-form" onSubmit={(event) => void upload(event)}>
        <Field label="File (PDF or photo, up to 10 MB)"><input name="file" type="file" accept=".pdf,.png,.jpg,.jpeg,.webp,.heic,application/pdf,image/*" required /></Field>
        <Field label="Type"><select name="category" defaultValue="waiver">{DOCUMENT_CATEGORIES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></Field>
        <Field label="Note" wide><input name="note" maxLength={1000} placeholder="Optional, e.g. signed 2023 paper waiver" /></Field>
        <div className="form-actions"><button className="primary-button" disabled={busy}>{busy ? 'Uploading…' : 'Upload document'}</button></div>
      </form>
      {documents.map((document) => <div className="commerce-offer-row" key={document.id}><div><strong>{document.filename}</strong><small>{DOCUMENT_CATEGORIES.find(([value]) => value === document.category)?.[1] ?? 'Other'} · {(document.size_bytes / 1024).toFixed(0)} KB · {formatStudioDate(document.created_at)}{document.note ? ` · ${document.note}` : ''}</small></div><div><button className="chip" onClick={() => void download(document)}>Download</button><button className="chip" disabled={busy} onClick={() => void remove(document)}>Remove</button></div></div>)}
      {documents.length === 0 && <EmptyCopy text="No documents yet. Upload old paper waivers, agreements or other client files." />}
    </article>
  )
}

function ClientSafetyWorkspace({ apiContext, client }: PageProps & { client: Client }) {
  const [safety, setSafety] = useState<ClientSafety | null>(null)
  const [services, setServices] = useState<Service[]>([])
  const [modalities, setModalities] = useState<Modality[]>([])
  const [serviceId, setServiceId] = useState('')
  const [eligibility, setEligibility] = useState<Eligibility | null>(null)
  const [activeTemplateId, setActiveTemplateId] = useState('')
  const [responses, setResponses] = useState<Record<string, FormResponseValue>>({})
  const [signedName, setSignedName] = useState('')
  const [showFlagForm, setShowFlagForm] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const loadSafety = useCallback(async () => {
    try {
      setError('')
      const [nextSafety, nextServices, nextModalities] = await Promise.all([
        apiRequest<ClientSafety>(`/api/v1/clients/${client.id}/safety`, apiContext),
        apiRequest<Service[]>('/api/v1/services', apiContext),
        apiRequest<Modality[]>('/api/v1/modalities', apiContext),
      ])
      const activeServices = nextServices.filter((service) => service.active)
      setSafety(nextSafety)
      setServices(activeServices)
      setModalities(nextModalities)
      setServiceId((current) => activeServices.some((service) => service.id === current) ? current : activeServices[0]?.id ?? '')
    } catch (requestError) {
      setError(errorMessage(requestError))
    }
  }, [apiContext, client.id])

  useEffect(() => {
    setActiveTemplateId('')
    setResponses({})
    setSignedName('')
    void loadSafety()
  }, [loadSafety])

  useEffect(() => {
    if (!serviceId) {
      setEligibility(null)
      return
    }
    let current = true
    apiRequest<Eligibility>(
      `/api/v1/clients/${client.id}/eligibility?service_id=${encodeURIComponent(serviceId)}`,
      apiContext,
    ).then((result) => {
      if (current) setEligibility(result)
    }).catch((requestError) => {
      if (current) setError(errorMessage(requestError))
    })
    return () => { current = false }
  }, [apiContext, client.id, serviceId, safety])

  const activeTemplate = safety?.templates.find((template) => template.id === activeTemplateId) ?? null
  const activeFlags = safety?.flags.filter((flag) => flag.active && (!flag.expires_at || Date.parse(flag.expires_at) > Date.now())) ?? []
  const pendingReviews = safety?.submissions.filter((submission) => submission.status === 'review_required') ?? []
  const completedTemplateIds = new Set(
    safety?.submissions
      .filter((submission) => ['complete', 'approved'].includes(submission.status) && (!submission.expires_at || Date.parse(submission.expires_at) > Date.now()))
      .map((submission) => submission.template_id) ?? [],
  )

  async function submitForm(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!activeTemplate) return
    try {
      setBusy(true)
      setError('')
      await apiRequest<FormSubmission>(`/api/v1/clients/${client.id}/form-submissions`, apiContext, {
        method: 'POST',
        body: { template_id: activeTemplate.id, responses, signed_name: signedName },
      })
      setActiveTemplateId('')
      setResponses({})
      setSignedName('')
      await loadSafety()
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  async function reviewSubmission(submission: FormSubmission, status: 'approved' | 'rejected') {
    try {
      setBusy(true)
      setError('')
      await apiRequest<FormSubmission>(`/api/v1/form-submissions/${submission.id}/review`, apiContext, {
        method: 'PATCH', body: { status, review_notes: status === 'approved' ? 'Readiness reviewed.' : 'Follow-up required.' },
      })
      await loadSafety()
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  async function createFlag(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    try {
      setBusy(true)
      setError('')
      await apiRequest(`/api/v1/clients/${client.id}/safety-flags`, apiContext, {
        method: 'POST',
        body: {
          modality_id: form.get('modality_id') || null,
          severity: form.get('severity'),
          reason: form.get('reason'),
        },
      })
      setShowFlagForm(false)
      await loadSafety()
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  async function resolveFlag(flagId: string) {
    try {
      setBusy(true)
      setError('')
      await apiRequest(`/api/v1/safety-flags/${flagId}`, apiContext, {
        method: 'PATCH', body: { active: false },
      })
      await loadSafety()
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  function latestSubmission(template: FormTemplate) {
    return safety?.submissions.find((submission) => submission.template_id === template.id)
  }

  function submissionStatus(template: FormTemplate) {
    const submission = latestSubmission(template)
    if (submission?.expires_at && Date.parse(submission.expires_at) <= Date.now()) return 'expired'
    return submission?.status ?? 'missing'
  }

  return (
    <section className="safety-workspace">
      <div className="safety-heading">
        <div><span className="eyebrow">Readiness & waivers</span><h3>Booking safety</h3></div>
        <button className="secondary-button" onClick={() => setShowFlagForm((visible) => !visible)}>{showFlagForm ? 'Close flag form' : 'Add safety flag'}</button>
      </div>
      {error && <InlineError message={error} onRetry={() => void loadSafety()} />}
      <div className="safety-summary">
        <article><span>Forms current</span><strong>{completedTemplateIds.size}/{safety?.templates.length ?? 0}</strong></article>
        <article><span>Needs review</span><strong>{pendingReviews.length}</strong></article>
        <article><span>Active flags</span><strong>{activeFlags.length}</strong></article>
      </div>
      {showFlagForm && (
        <form className="safety-form" onSubmit={createFlag}>
          <Field label="Severity"><select name="severity"><option value="warning">Warning</option><option value="block">Block booking</option></select></Field>
          <Field label="Modality"><select name="modality_id"><option value="">All modalities</option>{modalities.map((modality) => <option key={modality.id} value={modality.id}>{modality.name}</option>)}</select></Field>
          <Field label="Operational reason" wide><input name="reason" required placeholder="State the action staff must take" /></Field>
          <div className="form-actions"><button className="primary-button" disabled={busy}>Save flag</button></div>
        </form>
      )}
      <div className="eligibility-card">
        <Field label="Booking eligibility"><select value={serviceId} onChange={(event) => setServiceId(event.target.value)}>{services.map((service) => <option key={service.id} value={service.id}>{service.name}</option>)}</select></Field>
        {eligibility && (
          <div className={eligibility.eligible ? 'eligibility-result eligible' : 'eligibility-result blocked'}>
            <strong>{eligibility.eligible ? 'Eligible to book' : 'Booking blocked'}</strong>
            {[...eligibility.blocking_reasons, ...eligibility.warnings].map((reason) => <span key={reason}>{reason}</span>)}
            {eligibility.eligible && eligibility.warnings.length === 0 && <span>All required forms and safety controls are current.</span>}
          </div>
        )}
      </div>
      <div className="safety-columns">
        <div>
          <div className="subsection-heading"><span>Required forms</span><small>Current template versions</small></div>
          {safety?.templates.map((template) => {
            const submission = latestSubmission(template)
            return (
              <article className="safety-row" key={template.id}>
                <div><strong>{template.name}</strong><small>{humanize(template.kind)} · Version {template.version}{template.valid_for_days ? ` · ${template.valid_for_days} days` : ''}</small></div>
                <StatusPill status={submissionStatus(template)} />
                <button className="chip" onClick={() => { setActiveTemplateId(template.id); setResponses({}); setSignedName(`${client.first_name} ${client.last_name}`) }}>{submission ? 'Submit again' : 'Complete'}</button>
              </article>
            )
          })}
          {safety?.templates.length === 0 && <EmptyCopy text="No active forms are configured." />}
        </div>
        <div>
          <div className="subsection-heading"><span>Safety flags</span><small>Operational, non-clinical controls</small></div>
          {activeFlags.map((flag) => (
            <article className={`flag-row ${flag.severity}`} key={flag.id}>
              <div><strong>{humanize(flag.severity)}</strong><p>{flag.reason}</p><small>{modalities.find((modality) => modality.id === flag.modality_id)?.name ?? 'All modalities'}</small></div>
              <button className="chip" disabled={busy} onClick={() => void resolveFlag(flag.id)}>Resolve</button>
            </article>
          ))}
          {activeFlags.length === 0 && <EmptyCopy text="No active safety flags." />}
        </div>
      </div>
      {pendingReviews.length > 0 && (
        <div className="review-queue">
          <div className="subsection-heading"><span>Review queue</span><small>Readiness screening submissions</small></div>
          {pendingReviews.map((submission) => <div className="review-row" key={submission.id}><span>Submitted {formatDate(submission.submitted_at)}</span><div><button className="chip" disabled={busy} onClick={() => void reviewSubmission(submission, 'rejected')}>Reject</button><button className="chip active" disabled={busy} onClick={() => void reviewSubmission(submission, 'approved')}>Approve</button></div></div>)}
        </div>
      )}
      {activeTemplate && (
        <form className="form-completion" onSubmit={submitForm}>
          <div className="subsection-heading"><span>{activeTemplate.name}</span><button type="button" className="chip" onClick={() => setActiveTemplateId('')}>Close</button></div>
          <p>{activeTemplate.body}</p>
          {activeTemplate.questions.map((question) => (
            <Field key={question.key} label={question.label} wide>
              {question.type === 'boolean' ? (
                <select required={question.required} value={String(responses[question.key] ?? '')} onChange={(event) => setResponses((current) => ({ ...current, [question.key]: event.target.value === 'true' }))}>
                  <option value="">Select an answer</option><option value="true">Yes</option><option value="false">No</option>
                </select>
              ) : (
                <input required={question.required} value={String(responses[question.key] ?? '')} onChange={(event) => setResponses((current) => ({ ...current, [question.key]: event.target.value }))} />
              )}
            </Field>
          ))}
          {activeTemplate.requires_signature && <Field label="Electronic signature" wide><input required value={signedName} onChange={(event) => setSignedName(event.target.value)} /></Field>}
          <div className="form-actions"><button className="primary-button" disabled={busy}>{busy ? 'Submitting…' : 'Submit form'}</button></div>
        </form>
      )}
    </section>
  )
}

export function ResourcesPage({ apiContext, sessionRole }: PageProps & { sessionRole: OrganizationRole }) {
  const [resources, setResources] = useState<Resource[]>([])
  const [services, setServices] = useState<Service[]>([])
  const [locations, setLocations] = useState<Location[]>([])
  const [modalities, setModalities] = useState<Modality[]>([])
  const [tasks, setTasks] = useState<ResourceTask[]>([])
  const [mode, setMode] = useState<'resource' | 'service' | 'task' | null>(null)
  const [taskFilter, setTaskFilter] = useState<'active' | 'all' | ResourceTaskStatus>('active')
  const [measurementDrafts, setMeasurementDrafts] = useState<Record<string, string>>({})
  const [noteDrafts, setNoteDrafts] = useState<Record<string, string>>({})
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const canReadCatalog = ['owner', 'manager', 'front_desk', 'specialist'].includes(sessionRole)
  const canManageCatalog = ['owner', 'manager'].includes(sessionRole)
  const canCreateResources = ['owner', 'manager'].includes(sessionRole)
  const canManageResources = ['owner', 'manager', 'maintenance'].includes(sessionRole)
  const canOperate = ['owner', 'manager', 'front_desk', 'specialist', 'maintenance'].includes(sessionRole)

  const load = useCallback(async () => {
    try {
      setError('')
      const [nextResources, nextLocations, nextTasks] = await Promise.all([
        apiRequest<Resource[]>('/api/v1/resources', apiContext),
        apiRequest<Location[]>('/api/v1/locations', apiContext),
        apiRequest<ResourceTask[]>('/api/v1/resource-tasks', apiContext),
      ])
      setResources(nextResources)
      setLocations(nextLocations)
      setTasks(nextTasks)
      if (canReadCatalog) {
        const [nextServices, nextModalities] = await Promise.all([
          apiRequest<Service[]>('/api/v1/services', apiContext),
          apiRequest<Modality[]>('/api/v1/modalities', apiContext),
        ])
        setServices(nextServices)
        setModalities(nextModalities)
      } else {
        setServices([])
        setModalities([])
      }
    } catch (requestError) {
      setError(errorMessage(requestError))
    }
  }, [apiContext, canReadCatalog])

  useEffect(() => { void load() }, [load])

  async function createResource(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    await mutate('/api/v1/resources', {
      location_id: form.get('location_id'), modality_id: form.get('modality_id'), name: form.get('name'),
      kind: form.get('kind'), capacity: Number(form.get('capacity')), notes: form.get('notes'),
    })
  }

  async function createService(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    await mutate('/api/v1/services', {
      location_id: form.get('location_id'), modality_id: form.get('modality_id'), name: form.get('name'),
      description: form.get('description'), duration_minutes: Number(form.get('duration_minutes')),
      setup_buffer_minutes: Number(form.get('setup_buffer_minutes')), turnaround_buffer_minutes: Number(form.get('turnaround_buffer_minutes')),
      price_cents: Math.round(Number(form.get('price')) * 100), resource_ids: [form.get('resource_id')],
    })
  }

  async function createTask(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const dueAt = String(form.get('due_at') ?? '')
    const minimum = String(form.get('acceptable_min') ?? '')
    const maximum = String(form.get('acceptable_max') ?? '')
    await mutate('/api/v1/resource-tasks', {
      resource_id: form.get('resource_id'), task_type: form.get('task_type'), priority: form.get('priority'),
      title: form.get('title'), instructions: form.get('instructions'),
      due_at: dueAt ? new Date(dueAt).toISOString() : null,
      blocks_booking: form.get('blocks_booking') === 'true',
      measurement_label: form.get('measurement_label'), measurement_unit: form.get('measurement_unit'),
      acceptable_min: minimum ? Number(minimum) : null, acceptable_max: maximum ? Number(maximum) : null,
    })
  }

  async function mutate(path: string, body: object) {
    try {
      setBusy(true)
      setError('')
      await apiRequest(path, apiContext, { method: 'POST', body })
      setMode(null)
      await load()
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  async function updateResource(resource: Resource, status: ResourceStatus) {
    try {
      setBusy(true)
      const updated = await apiRequest<Resource>(`/api/v1/resources/${resource.id}`, apiContext, { method: 'PATCH', body: { status } })
      setResources((current) => current.map((entry) => entry.id === updated.id ? updated : entry))
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  async function updateTask(task: ResourceTask, status: ResourceTaskStatus) {
    const measurement = measurementDrafts[task.id]?.trim()
    try {
      setBusy(true)
      setError('')
      await apiRequest<ResourceTask>(`/api/v1/resource-tasks/${task.id}`, apiContext, {
        method: 'PATCH',
        body: {
          status,
          ...(status === 'completed' ? {
            completion_notes: noteDrafts[task.id] ?? '',
            measurement_value: measurement ? Number(measurement) : null,
          } : {}),
        },
      })
      await load()
    } catch (requestError) {
      setError(errorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  const activeTasks = tasks.filter((task) => ['open', 'in_progress'].includes(task.status))
  const visibleTasks = tasks.filter((task) => {
    if (taskFilter === 'all') return true
    if (taskFilter === 'active') return ['open', 'in_progress'].includes(task.status)
    return task.status === taskFilter
  })
  const overdueTasks = activeTasks.filter((task) => task.due_at && Date.parse(task.due_at) < Date.now())

  return (
    <div className="page">
      <PageHeading eyebrow="Studio infrastructure" title="Resources & operations" description="Coordinate rooms, equipment, sanitation, readings, maintenance, downtime, and bookable services.">
        {canManageCatalog && <button className="secondary-button" onClick={() => setMode(mode === 'service' ? null : 'service')}>Add service</button>}
        {canCreateResources && <button className="secondary-button" onClick={() => setMode(mode === 'resource' ? null : 'resource')}>Add resource</button>}
        {canOperate && <button className="primary-button" onClick={() => setMode(mode === 'task' ? null : 'task')}>New operation task</button>}
      </PageHeading>
      {error && <InlineError message={error} onRetry={() => void load()} />}
      {mode === 'resource' && canCreateResources && <ResourceForm locations={locations} modalities={modalities} busy={busy} onSubmit={createResource} />}
      {mode === 'service' && <ServiceForm locations={locations} modalities={modalities} resources={resources} busy={busy} onSubmit={createService} />}
      {mode === 'task' && <ResourceTaskForm resources={resources} busy={busy} onSubmit={createTask} />}
      <section className="resource-summary">
        {resourceStatuses.map((status) => <article key={status}><span>{humanize(status)}</span><strong>{resources.filter((resource) => resource.status === status).length}</strong></article>)}
      </section>
      <section className="workspace-grid resources-grid">
        <article className="panel list-panel">
          <div className="panel-heading"><div><span className="eyebrow">Rooms & equipment</span><h2>Resource readiness</h2></div></div>
          {resources.map((resource) => (
            <div className="resource-card" key={resource.id}>
              <div><span className="resource-mark">{resource.name.slice(0, 1)}</span><span><strong>{resource.name}</strong><small>{humanize(resource.kind)} · Capacity {resource.capacity}</small></span></div>
              <StatusPill status={resource.status} />
              <p>{resource.notes || 'No operational notes.'}</p>
              {canManageResources && <div className="chip-row">{resourceStatuses.map((status) => <button key={status} disabled={busy} className={resource.status === status ? 'chip active' : 'chip'} onClick={() => void updateResource(resource, status)}>{humanize(status)}</button>)}</div>}
            </div>
          ))}
        </article>
        {canReadCatalog && <article className="panel list-panel">
          <div className="panel-heading"><div><span className="eyebrow">Service catalog</span><h2>Bookable services</h2></div></div>
          {services.map((service) => (
            <div className="service-card" key={service.id}>
              <span className="modality-dot" style={{ background: modalities.find((item) => item.id === service.modality_id)?.accent_color }} />
              <div><strong>{service.name}</strong><small>{service.duration_minutes} min session · {service.total_block_minutes} min resource block</small><p>{service.description}</p></div>
              <strong>{formatMoney(service.price_cents)}</strong>
            </div>
          ))}
        </article>}
      </section>
      <section className="resource-task-workspace">
        <div className="task-summary">
          <article><span>Open queue</span><strong>{activeTasks.length}</strong></article>
          <article><span>Booking blocks</span><strong>{activeTasks.filter((task) => task.blocks_booking).length}</strong></article>
          <article><span>Overdue</span><strong>{overdueTasks.length}</strong></article>
          <article><span>Critical</span><strong>{activeTasks.filter((task) => task.priority === 'critical').length}</strong></article>
        </div>
        <article className="panel resource-task-panel">
          <div className="panel-heading">
            <div><span className="eyebrow">Operational readiness</span><h2>Resource task board</h2></div>
            <select aria-label="Filter resource tasks" value={taskFilter} onChange={(event) => setTaskFilter(event.target.value as typeof taskFilter)}>
              <option value="active">Active</option><option value="open">Open</option><option value="in_progress">In progress</option><option value="completed">Completed</option><option value="canceled">Canceled</option><option value="all">All</option>
            </select>
          </div>
          {visibleTasks.length === 0 ? <EmptyCopy text="No resource tasks match this filter." /> : (
            <div className="task-board">
              {visibleTasks.map((task) => {
                const resource = resources.find((item) => item.id === task.resource_id)
                const outOfRange = task.measurement_value !== null && (
                  (task.acceptable_min !== null && task.measurement_value < task.acceptable_min)
                  || (task.acceptable_max !== null && task.measurement_value > task.acceptable_max)
                )
                return (
                  <article className={`resource-task-card priority-${task.priority}`} key={task.id}>
                    <div className="task-card-heading">
                      <div><span>{humanize(task.task_type)} · {resource?.name ?? 'Resource'}</span><strong>{task.title}</strong></div>
                      <div><StatusPill status={task.status} /><span className={`priority-badge priority-${task.priority}`}>{humanize(task.priority)}</span></div>
                    </div>
                    <p>{task.instructions || 'No additional instructions.'}</p>
                    <div className="task-meta">
                      <span>{task.due_at ? `Due ${formatDateTime(task.due_at)}` : 'No due time'}</span>
                      <span>{task.blocks_booking ? 'Blocks booking' : 'Does not block booking'}</span>
                      {task.measurement_label && <span>{task.measurement_value === null ? `${task.measurement_label} pending` : `${task.measurement_label}: ${task.measurement_value}${task.measurement_unit ? ` ${task.measurement_unit}` : ''}`}</span>}
                    </div>
                    {outOfRange && <div className="task-alert">Reading is outside the accepted range. The resource remains out of service.</div>}
                    {canOperate && ['open', 'in_progress'].includes(task.status) && (
                      <div className="task-completion">
                        {task.measurement_label && <Field label={`${task.measurement_label}${task.measurement_unit ? ` (${task.measurement_unit})` : ''}`}><input type="number" step="any" value={measurementDrafts[task.id] ?? ''} onChange={(event) => setMeasurementDrafts((current) => ({ ...current, [task.id]: event.target.value }))} /></Field>}
                        <Field label="Completion notes"><input value={noteDrafts[task.id] ?? ''} onChange={(event) => setNoteDrafts((current) => ({ ...current, [task.id]: event.target.value }))} /></Field>
                        <div className="task-actions">
                          {task.status === 'open' && <button className="chip" disabled={busy} onClick={() => void updateTask(task, 'in_progress')}>Start</button>}
                          <button className="chip" disabled={busy} onClick={() => void updateTask(task, 'canceled')}>Cancel</button>
                          <button className="chip active" disabled={busy} onClick={() => void updateTask(task, 'completed')}>Complete</button>
                        </div>
                      </div>
                    )}
                    {task.completion_notes && <small className="task-notes">{task.completion_notes}</small>}
                  </article>
                )
              })}
            </div>
          )}
        </article>
      </section>
    </div>
  )
}

export function CalendarPage({ apiContext }: PageProps) {
  const [date, setDate] = useState(todayKey())
  const [clients, setClients] = useState<Client[]>([])
  const [services, setServices] = useState<Service[]>([])
  const [resources, setResources] = useState<Resource[]>([])
  const [locations, setLocations] = useState<Location[]>([])
  const [appointments, setAppointments] = useState<Appointment[]>([])
  const [serviceId, setServiceId] = useState('')
  const [clientId, setClientId] = useState('')
  const [availability, setAvailability] = useState<Availability | null>(null)
  const [eligibility, setEligibility] = useState<Eligibility | null>(null)
  const [selectedSlot, setSelectedSlot] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [team, setTeam] = useState<TeamMember[]>([])
  const [staffUserId, setStaffUserId] = useState('')

  const load = useCallback(async () => {
    try {
      setError('')
      const [nextClients, nextServices, nextResources, nextLocations, nextAppointments] = await Promise.all([
        apiRequest<Client[]>('/api/v1/clients?status=active', apiContext), apiRequest<Service[]>('/api/v1/services', apiContext),
        apiRequest<Resource[]>('/api/v1/resources', apiContext), apiRequest<Location[]>('/api/v1/locations', apiContext),
        apiRequest<Appointment[]>('/api/v1/appointments', apiContext),
      ])
      setClients(nextClients); setServices(nextServices.filter((service) => service.active)); setResources(nextResources); setLocations(nextLocations); setAppointments(nextAppointments)
      apiRequest<Team>('/api/v1/team', apiContext).then((result) => setTeam(result.members.filter((member) => member.active && member.role !== 'client'))).catch(() => setTeam([]))
      setClientId((current) => current || nextClients[0]?.id || '')
      setServiceId((current) => current || nextServices.find((service) => service.active)?.id || '')
    } catch (requestError) { setError(errorMessage(requestError)) }
  }, [apiContext])

  useEffect(() => { void load() }, [load])

  const selectedService = services.find((service) => service.id === serviceId)
  const serviceLocationId = selectedService?.location_id
  useEffect(() => { setStaffUserId('') }, [serviceLocationId])
  useEffect(() => {
    if (!selectedService) { setAvailability(null); return }
    const path = `/api/v1/availability?location_id=${encodeURIComponent(selectedService.location_id)}&service_id=${encodeURIComponent(selectedService.id)}&date=${date}`
    apiRequest<Availability>(path, apiContext).then((result) => { setAvailability(result); setSelectedSlot('') }).catch((requestError) => setError(errorMessage(requestError)))
  }, [apiContext, date, selectedService])

  useEffect(() => {
    if (!selectedService || !clientId) { setEligibility(null); return }
    let current = true
    apiRequest<Eligibility>(`/api/v1/clients/${clientId}/eligibility?service_id=${encodeURIComponent(selectedService.id)}`, apiContext)
      .then((result) => { if (current) setEligibility(result) })
      .catch((requestError) => { if (current) setError(errorMessage(requestError)) })
    return () => { current = false }
  }, [apiContext, clientId, selectedService])

  const dayAppointments = useMemo(() => appointments.filter((appointment) => localDateKey(appointment.starts_at) === date), [appointments, date])

  const [busyId, setBusyId] = useState('')

  async function transition(appointment: Appointment, status: AppointmentStatus) {
    try {
      setBusyId(appointment.id); setError('')
      await apiRequest<Appointment>(`/api/v1/appointments/${appointment.id}/status`, apiContext, { method: 'PATCH', body: { status } })
      await load()
    } catch (requestError) { setError(errorMessage(requestError)) } finally { setBusyId('') }
  }

  async function book() {
    const slot = availability?.slots.find((entry) => entry.starts_at === selectedSlot)
    if (!selectedService || !clientId || !slot) return
    try {
      setBusy(true); setError('')
      await apiRequest<Appointment>('/api/v1/appointments', apiContext, { method: 'POST', body: {
        location_id: selectedService.location_id, client_id: clientId, service_id: selectedService.id,
        resource_id: slot.resource_ids[0], starts_at: slot.starts_at, staff_user_id: staffUserId || null,
      } })
      await load()
      setSelectedSlot('')
      const refreshed = await apiRequest<Availability>(`/api/v1/availability?location_id=${selectedService.location_id}&service_id=${selectedService.id}&date=${date}`, apiContext)
      setAvailability(refreshed)
    } catch (requestError) { setError(errorMessage(requestError)) } finally { setBusy(false) }
  }

  return (
    <div className="page">
      <PageHeading eyebrow="Resource-aware scheduling" title="Calendar" description="Book against live resource capacity with setup, service, and turnaround time protected.">
        <Field label="Operating date"><input type="date" value={date} onChange={(event) => setDate(event.target.value)} /></Field>
      </PageHeading>
      {error && <InlineError message={error} onRetry={() => void load()} />}
      <section className="calendar-grid">
        <article className="panel booking-panel">
          <div className="panel-heading"><div><span className="eyebrow">New booking</span><h2>Reserve a session</h2></div></div>
          <Field label="Client"><select value={clientId} onChange={(event) => setClientId(event.target.value)}>{clients.map((client) => <option key={client.id} value={client.id}>{client.first_name} {client.last_name}</option>)}</select></Field>
          <Field label="Service"><select value={serviceId} onChange={(event) => setServiceId(event.target.value)}>{services.map((service) => <option key={service.id} value={service.id}>{service.name} · {service.duration_minutes} min</option>)}</select></Field>
          <Field label="Specialist (optional)"><select value={staffUserId} onChange={(event) => setStaffUserId(event.target.value)}><option value="">Not assigned</option>{team.filter((member) => !selectedService || member.role === 'owner' || member.location_ids.length === 0 || member.location_ids.includes(selectedService.location_id)).map((member) => <option key={member.user_id} value={member.user_id}>{member.full_name || member.email}</option>)}</select></Field>
          {eligibility && <div className={eligibility.eligible ? 'eligibility-result eligible' : 'eligibility-result blocked'}><strong>{eligibility.eligible ? 'Client is eligible' : 'Booking blocked'}</strong>{[...eligibility.blocking_reasons, ...eligibility.warnings].map((reason) => <span key={reason}>{reason}</span>)}</div>}
          <div className="slot-section"><span>Available start times</span><div className="slot-grid">{availability?.slots.map((slot) => <button key={slot.starts_at} className={selectedSlot === slot.starts_at ? 'slot active' : 'slot'} onClick={() => setSelectedSlot(slot.starts_at)}>{formatTime(slot.starts_at)}<small>{slot.resource_ids.length} ready</small></button>)}</div>{availability && availability.slots.length === 0 && <EmptyCopy text="No compatible resources are available on this date." />}</div>
          <button className="primary-button full-button" disabled={!selectedSlot || busy || eligibility?.eligible === false} onClick={() => void book()}>{busy ? 'Booking…' : 'Confirm booking'}</button>
        </article>
        <SchedulePanel appointments={dayAppointments} clients={clients} services={services} resources={resources} locations={locations} team={team} busyId={busyId} onTransition={(appointment, status) => void transition(appointment, status)} />
      </section>
    </div>
  )
}

export function TodayPage({ apiContext }: PageProps) {
  const [appointments, setAppointments] = useState<Appointment[]>([])
  const [clients, setClients] = useState<Client[]>([])
  const [services, setServices] = useState<Service[]>([])
  const [error, setError] = useState('')
  const [busyId, setBusyId] = useState('')

  const load = useCallback(async () => {
    try {
      setError('')
      const [nextAppointments, nextClients, nextServices] = await Promise.all([
        apiRequest<Appointment[]>('/api/v1/appointments', apiContext), apiRequest<Client[]>('/api/v1/clients', apiContext), apiRequest<Service[]>('/api/v1/services', apiContext),
      ])
      setAppointments(nextAppointments.filter((appointment) => localDateKey(appointment.starts_at) === todayKey()))
      setClients(nextClients); setServices(nextServices)
    } catch (requestError) { setError(errorMessage(requestError)) }
  }, [apiContext])

  useEffect(() => { void load() }, [load])

  async function transition(appointment: Appointment, status: AppointmentStatus) {
    try {
      setBusyId(appointment.id); setError('')
      const updated = await apiRequest<Appointment>(`/api/v1/appointments/${appointment.id}/status`, apiContext, { method: 'PATCH', body: { status } })
      setAppointments((current) => current.map((entry) => entry.id === updated.id ? updated : entry))
    } catch (requestError) { setError(errorMessage(requestError)) } finally { setBusyId('') }
  }

  return (
    <div className="page">
      <PageHeading eyebrow="Live operating day" title="Today" description="Move each guest from arrival through service and room turnaround with an auditable status trail." />
      {error && <InlineError message={error} onRetry={() => void load()} />}
      <section className="today-summary"><article><strong>{appointments.length}</strong><span>sessions today</span></article><article><strong>{appointments.filter((item) => ['checked_in', 'ready', 'in_service'].includes(item.status)).length}</strong><span>currently on site</span></article><article><strong>{appointments.filter((item) => item.status === 'turnaround_required').length}</strong><span>turnarounds needed</span></article></section>
      <article className="panel operating-list">
        {appointments.length === 0 ? <EmptyCopy text="No sessions are scheduled for today." /> : appointments.map((appointment) => {
          const client = clients.find((entry) => entry.id === appointment.client_id)
          const service = services.find((entry) => entry.id === appointment.service_id)
          return <div className="operating-row" key={appointment.id}><time>{formatTime(appointment.starts_at)}</time><span className="modality-dot" /><div><strong>{client ? `${client.first_name} ${client.last_name}` : 'Client'}</strong><small>{service?.name ?? 'Recovery session'} · {formatDuration(appointment.starts_at, appointment.ends_at)}</small></div><StatusPill status={appointment.status} /><AppointmentActions appointment={appointment} busy={busyId === appointment.id} onTransition={(entry, status) => void transition(entry, status)} /></div>
        })}
      </article>
    </div>
  )
}

function ResourceForm({ locations, modalities, busy, onSubmit }: { locations: Location[]; modalities: Modality[]; busy: boolean; onSubmit: (event: FormEvent<HTMLFormElement>) => void }) {
  return <form className="operation-form" onSubmit={onSubmit}><Field label="Location"><select name="location_id" required>{locations.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></Field><Field label="Modality"><select name="modality_id" required>{modalities.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></Field><Field label="Resource name"><input name="name" required /></Field><Field label="Kind"><select name="kind">{resourceKinds.map((item) => <option key={item} value={item}>{humanize(item)}</option>)}</select></Field><Field label="Capacity"><input name="capacity" type="number" min="1" defaultValue="1" required /></Field><Field label="Notes" wide><textarea name="notes" rows={2} /></Field><div className="form-actions"><button className="primary-button" disabled={busy}>Save resource</button></div></form>
}

function ResourceTaskForm({ resources, busy, onSubmit }: { resources: Resource[]; busy: boolean; onSubmit: (event: FormEvent<HTMLFormElement>) => void }) {
  return <form className="operation-form resource-task-form" onSubmit={onSubmit}><Field label="Resource"><select name="resource_id" required>{resources.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></Field><Field label="Task type"><select name="task_type">{resourceTaskTypes.filter((item) => item !== 'turnaround').map((item) => <option key={item} value={item}>{humanize(item)}</option>)}</select></Field><Field label="Priority"><select name="priority">{resourceTaskPriorities.map((item) => <option key={item} value={item}>{humanize(item)}</option>)}</select></Field><Field label="Due"><input name="due_at" type="datetime-local" /></Field><Field label="Title" wide><input name="title" required placeholder="Describe the readiness work" /></Field><Field label="Booking impact"><select name="blocks_booking" defaultValue="true"><option value="true">Block booking until resolved</option><option value="false">Track without blocking</option></select></Field><Field label="Measurement label"><input name="measurement_label" placeholder="pH, temperature, pressure…" /></Field><Field label="Measurement unit"><input name="measurement_unit" placeholder="pH, °F, PSI…" /></Field><Field label="Acceptable minimum"><input name="acceptable_min" type="number" step="any" /></Field><Field label="Acceptable maximum"><input name="acceptable_max" type="number" step="any" /></Field><Field label="Instructions" wide><textarea name="instructions" rows={2} /></Field><div className="form-actions"><button className="primary-button" disabled={busy}>Create task</button></div></form>
}

function ServiceForm({ locations, modalities, resources, busy, onSubmit }: { locations: Location[]; modalities: Modality[]; resources: Resource[]; busy: boolean; onSubmit: (event: FormEvent<HTMLFormElement>) => void }) {
  return <form className="operation-form" onSubmit={onSubmit}><Field label="Location"><select name="location_id" required>{locations.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></Field><Field label="Modality"><select name="modality_id" required>{modalities.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></Field><Field label="Service name"><input name="name" required /></Field><Field label="Compatible resource"><select name="resource_id" required>{resources.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></Field><Field label="Duration"><input name="duration_minutes" type="number" min="1" defaultValue="60" required /></Field><Field label="Setup buffer"><input name="setup_buffer_minutes" type="number" min="0" defaultValue="5" required /></Field><Field label="Turnaround buffer"><input name="turnaround_buffer_minutes" type="number" min="0" defaultValue="15" required /></Field><Field label="Price"><input name="price" type="number" min="0" step="0.01" defaultValue="49" required /></Field><Field label="Description" wide><textarea name="description" rows={2} /></Field><div className="form-actions"><button className="primary-button" disabled={busy}>Save service</button></div></form>
}

function staffName(team: TeamMember[], userId?: string | null) {
  const member = userId ? team.find((entry) => entry.user_id === userId) : undefined
  return member ? ` · with ${member.full_name || member.email}` : ''
}

function SchedulePanel({ appointments, clients, services, team = [], busyId, onTransition }: { appointments: Appointment[]; clients: Client[]; services: Service[]; resources: Resource[]; locations: Location[]; team?: TeamMember[]; busyId: string; onTransition: (appointment: Appointment, status: AppointmentStatus) => void }) {
  return <article className="panel schedule-day"><div className="panel-heading"><div><span className="eyebrow">Daily schedule</span><h2>{appointments.length} sessions</h2></div></div>{appointments.length === 0 ? <EmptyCopy text="No sessions booked on this date." /> : appointments.map((appointment) => { const client = clients.find((entry) => entry.id === appointment.client_id); const service = services.find((entry) => entry.id === appointment.service_id); return <div className="appointment with-actions" key={appointment.id}><time>{formatTime(appointment.starts_at)}</time><span className="modality-dot" /><div><strong>{client ? `${client.first_name} ${client.last_name}` : 'Client'}</strong><span>{service?.name ?? 'Recovery session'} · {formatDuration(appointment.starts_at, appointment.ends_at)}{staffName(team, appointment.staff_user_id)}</span></div><StatusPill status={appointment.status} /><AppointmentActions appointment={appointment} busy={busyId === appointment.id} onTransition={onTransition} /></div> })}</article>
}

const cancelableStatuses: AppointmentStatus[] = ['held', 'confirmed', 'checked_in', 'ready']
const noShowStatuses: AppointmentStatus[] = ['confirmed', 'checked_in']

function AppointmentActions({ appointment, busy, onTransition }: { appointment: Appointment; busy: boolean; onTransition: (appointment: Appointment, status: AppointmentStatus) => void }) {
  const next = nextStatus(appointment.status)
  function confirmThen(status: AppointmentStatus, question: string) { if (window.confirm(question)) onTransition(appointment, status) }
  return <div className="appointment-actions">{next && <button className="secondary-button" disabled={busy} onClick={() => onTransition(appointment, next)}>{humanize(next)}</button>}{noShowStatuses.includes(appointment.status) && <button className="chip" disabled={busy} onClick={() => confirmThen('no_show', 'Mark this session as a no-show?')}>No-show</button>}{cancelableStatuses.includes(appointment.status) && <button className="chip danger" disabled={busy} onClick={() => confirmThen('canceled', 'Cancel this session? The room or equipment will be released.')}>Cancel</button>}</div>
}

export function PageHeading({ eyebrow, title, description, children }: { eyebrow: string; title: string; description: string; children?: React.ReactNode }) {
  return <section className="page-heading"><div><span className="eyebrow">{eyebrow}</span><h1>{title}</h1><p>{description}</p></div>{children && <div className="heading-actions">{children}</div>}</section>
}

export function Field({ label, wide, children }: { label: string; wide?: boolean; children: React.ReactNode }) { return <label className={wide ? 'field wide' : 'field'}><span>{label}</span>{children}</label> }
export function Detail({ label, value }: { label: string; value: string }) { return <div><span>{label}</span><strong>{value}</strong></div> }
export function StatusPill({ status }: { status: string }) { return <span className={`status-pill status-${status}`}>{humanize(status)}</span> }
export function EmptyCopy({ text }: { text: string }) { return <div className="empty-state compact"><strong>Nothing here yet</strong><span>{text}</span></div> }
export function InlineError({ message, onRetry }: { message: string; onRetry: () => void }) { return <div className="inline-error"><span>{message}</span><button onClick={onRetry}>Try again</button></div> }
function initials(first: string, last: string) { return `${first.slice(0, 1)}${last.slice(0, 1)}`.toUpperCase() }
function humanize(value: string) { return value.replace(/_/g, ' ').replace(/\b\w/g, (letter: string) => letter.toUpperCase()) }
function errorMessage(error: unknown) { return error instanceof Error ? error.message : 'Unable to complete this request' }
function formatMoney(cents: number) { return new Intl.NumberFormat(undefined, { style: 'currency', currency: 'USD' }).format(cents / 100) }
function formatDate(value: string) { return formatStudioDate(value) }
function formatDateTime(value: string) { return formatStudioDateTime(value) }
function formatTime(value: string) { return formatStudioTime(value) }
function formatDuration(start: string, end: string) { return `${Math.round((new Date(end).getTime() - new Date(start).getTime()) / 60_000)} min` }
function todayKey() { return studioDateKey() }
function localDateKey(value: string) { return studioDateKey(value) }
function nextStatus(status: AppointmentStatus): AppointmentStatus | null {
  const transitions: Partial<Record<AppointmentStatus, AppointmentStatus>> = { confirmed: 'checked_in', checked_in: 'ready', ready: 'in_service', in_service: 'turnaround_required' }
  return transitions[status] ?? null
}
