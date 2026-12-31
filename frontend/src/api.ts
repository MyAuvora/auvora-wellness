export type OrganizationRole =
  | 'owner'
  | 'manager'
  | 'front_desk'
  | 'specialist'
  | 'maintenance'
  | 'client'

export type ClientStatus = 'active' | 'inactive' | 'archived'
export type ResourceStatus = 'available' | 'maintenance' | 'out_of_service'
export type ResourceKind = 'room' | 'equipment' | 'station'
export type ResourceTaskType =
  | 'turnaround'
  | 'cleaning'
  | 'sanitation'
  | 'chemistry'
  | 'inspection'
  | 'maintenance'
  | 'repair'
export type ResourceTaskStatus = 'open' | 'in_progress' | 'completed' | 'canceled'
export type ResourceTaskPriority = 'routine' | 'high' | 'critical'
export type AppointmentStatus =
  | 'draft'
  | 'held'
  | 'confirmed'
  | 'checked_in'
  | 'ready'
  | 'in_service'
  | 'turnaround_required'
  | 'completed'
  | 'canceled'
  | 'late_canceled'
  | 'no_show'
export type CommunicationChannel = 'email' | 'sms'
export type CommunicationDirection = 'inbound' | 'outbound'
export type CommunicationKind =
  | 'manual'
  | 'appointment_confirmation'
  | 'appointment_reminder'
  | 'appointment_cancellation'
  | 'intake_reminder'
  | 'post_visit'
  | 'credit_alert'
  | 'receipt'
export type CommunicationStatus = 'draft' | 'queued' | 'sent' | 'delivered' | 'failed' | 'canceled'

export interface SessionDetails {
  organization_id: string
  organization_name: string
  organization_slug: string
  timezone: string
  role: OrganizationRole
  location_ids: string[]
  all_locations: boolean
  demo_available?: boolean
}

export interface TeamMember {
  membership_id: string
  user_id: string
  full_name: string
  email: string
  role: OrganizationRole
  active: boolean
  location_ids: string[]
}

export interface StaffInvitation {
  id: string
  email: string
  full_name: string
  role: OrganizationRole
  location_ids: string[]
  status: string
  created_at: string
}

export interface Team {
  members: TeamMember[]
  invitations: StaffInvitation[]
}

export interface LocationHoursEntry {
  day_of_week: number
  closed: boolean
  opens_at: string
  closes_at: string
}

export interface LocationSettings {
  id: string
  name: string
  slug: string
  timezone: string
  address_line1: string
  address_line2: string
  city: string
  region: string
  postal_code: string
  phone: string
  active: boolean
  hours: LocationHoursEntry[]
}

export interface StudioSettings {
  organization: { name: string; slug: string; descriptor: string; timezone: string }
  locations: LocationSettings[]
  can_manage_organization: boolean
  can_manage_locations: boolean
}

export interface Location {
  id: string
  name: string
  slug: string
  timezone: string
  city: string
  region: string
  phone: string
  sales_tax_rate_bps?: number
  active: boolean
}

export interface Modality {
  id: string
  key: string
  name: string
  accent_color: string
  active: boolean
}

export type LeadStage = 'new' | 'contacted' | 'trial_booked' | 'won' | 'lost'
export type LeadSource = 'walk_in' | 'website' | 'phone' | 'referral' | 'social' | 'event' | 'other'

export interface Lead {
  id: string
  first_name: string
  last_name: string
  email: string
  phone: string
  postal_code: string
  city: string
  source: LeadSource
  interest: string
  location_id: string | null
  stage: LeadStage
  next_follow_up_on: string | null
  last_contacted_at: string | null
  notes: string
  converted_client_id: string | null
  created_at: string
}

export interface LeadConversion {
  lead: Lead
  client_id: string
  existing_client: boolean
}

export interface Client {
  id: string
  first_name: string
  last_name: string
  email: string
  phone: string
  postal_code: string
  city: string
  date_of_birth: string | null
  status: ClientStatus
  home_location_id: string | null
  notes: string
  created_at: string
}

export interface CommunicationPreference {
  client_id: string
  email_enabled: boolean
  sms_enabled: boolean
  marketing_email_opt_in: boolean
  marketing_sms_opt_in: boolean
  email_opted_out_at: string | null
  sms_opted_out_at: string | null
  updated_at: string
}

export interface CommunicationTemplate {
  id: string
  location_id: string | null
  key: string
  name: string
  channel: CommunicationChannel
  kind: CommunicationKind
  subject: string
  body: string
  marketing: boolean
  active: boolean
  updated_at: string
}

export interface CommunicationMessage {
  id: string
  thread_id: string
  client_id: string
  appointment_id: string | null
  template_id: string | null
  direction: CommunicationDirection
  channel: CommunicationChannel
  kind: CommunicationKind
  status: CommunicationStatus
  marketing: boolean
  subject: string
  body: string
  recipient: string
  scheduled_for: string
  sent_at: string | null
  delivered_at: string | null
  attempt_count: number
  last_error: string
  provider_message_id: string | null
  created_at: string
}

export interface CommunicationThreadSummary {
  id: string
  client_id: string
  client_name: string
  location_id: string
  subject: string
  closed: boolean
  unread_count: number
  last_message_at: string | null
  last_message_preview: string
  last_message_status: CommunicationStatus | null
  preference: CommunicationPreference
}

export interface CommunicationThread extends CommunicationThreadSummary {
  messages: CommunicationMessage[]
}

export interface Service {
  id: string
  location_id: string
  modality_id: string
  name: string
  description: string
  duration_minutes: number
  setup_buffer_minutes: number
  turnaround_buffer_minutes: number
  price_cents: number
  requires_staff: boolean
  active: boolean
  total_block_minutes: number
}

export interface Appointment {
  id: string
  location_id: string
  client_id: string
  service_id: string
  starts_at: string
  ends_at: string
  status: AppointmentStatus
  source: string
  notes: string
  staff_user_id?: string | null
}

export interface Resource {
  id: string
  location_id: string
  modality_id: string
  name: string
  kind: ResourceKind
  status: ResourceStatus
  capacity: number
  notes: string
}

export interface ResourceTask {
  id: string
  location_id: string
  resource_id: string
  appointment_id: string | null
  task_type: ResourceTaskType
  status: ResourceTaskStatus
  priority: ResourceTaskPriority
  title: string
  instructions: string
  due_at: string | null
  blocks_booking: boolean
  measurement_label: string
  measurement_unit: string
  acceptable_min: number | null
  acceptable_max: number | null
  measurement_value: number | null
  started_at: string | null
  completed_at: string | null
  completion_notes: string
  created_by_user_id: string | null
  completed_by_user_id: string | null
  created_at: string
  updated_at: string
}

export interface AvailabilitySlot {
  starts_at: string
  ends_at: string
  resource_ids: string[]
}

export interface Availability {
  location_id: string
  service_id: string
  date: string
  timezone: string
  slots: AvailabilitySlot[]
}

export type FormKind = 'liability_waiver' | 'readiness' | 'safety_screening' | 'purchase_agreement'
export type FormSubmissionStatus = 'complete' | 'review_required' | 'approved' | 'rejected'
export type SafetyFlagSeverity = 'warning' | 'block'
export type FormResponseValue = boolean | string

export interface FormQuestion {
  key: string
  label: string
  type: 'boolean' | 'text'
  required: boolean
}

export function pickPurchaseAgreement(templates: FormTemplate[], locationId: string): FormTemplate | undefined {
  const active = templates.filter((template) => template.kind === 'purchase_agreement' && template.active)
  const scoped = active.filter((template) => template.location_id === locationId)
  const pool = scoped.length ? scoped : active.filter((template) => template.location_id === null)
  return pool.reduce<FormTemplate | undefined>((best, template) => (!best || template.version > best.version ? template : best), undefined)
}

export interface FormTemplate {
  id: string
  location_id: string | null
  modality_id: string | null
  name: string
  kind: FormKind
  version: number
  body: string
  questions: FormQuestion[]
  requires_signature: boolean
  required_before_booking: boolean
  valid_for_days: number | null
  active: boolean
  created_at: string
}

export interface FormSubmission {
  id: string
  client_id: string
  template_id: string
  appointment_id: string | null
  template_version: number
  status: FormSubmissionStatus
  responses: Record<string, FormResponseValue>
  signed_name: string
  signed_at: string | null
  expires_at: string | null
  submitted_at: string
  reviewed_by_user_id: string | null
  reviewed_at: string | null
  review_notes: string
}

export interface SafetyFlag {
  id: string
  client_id: string
  modality_id: string | null
  severity: SafetyFlagSeverity
  reason: string
  active: boolean
  expires_at: string | null
  created_by_user_id: string | null
  created_at: string
}

export interface ClientSafety {
  templates: FormTemplate[]
  submissions: FormSubmission[]
  flags: SafetyFlag[]
}

export interface Eligibility {
  client_id: string
  service_id: string
  eligible: boolean
  blocking_reasons: string[]
  warnings: string[]
  missing_template_ids: string[]
}

export type BillingInterval = 'monthly' | 'annual'
export type ClientMembershipStatus =
  | 'pending'
  | 'active'
  | 'paused'
  | 'past_due'
  | 'canceled'
  | 'expired'
export type CreditEntryType =
  | 'membership_grant'
  | 'package_grant'
  | 'redemption'
  | 'reversal'
  | 'expiration'
  | 'adjustment'

export interface MembershipPlan {
  id: string
  modality_id: string | null
  name: string
  description: string
  price_cents: number
  billing_interval: BillingInterval
  included_credits: number
  active: boolean
  created_at: string
}

export interface ClientMembership {
  id: string
  client_id: string
  plan_id: string
  status: ClientMembershipStatus
  starts_on: string
  renews_on: string | null
  ends_on: string | null
  status_reason: string
  created_at: string
}

export interface PackageOffer {
  id: string
  modality_id: string | null
  name: string
  description: string
  price_cents: number
  included_credits: number
  valid_for_days: number
  active: boolean
  created_at: string
}

export interface ClientPackage {
  id: string
  client_id: string
  package_offer_id: string
  credits_granted: number
  issued_at: string
  expires_at: string
  note: string
}

export interface CreditLedgerEntry {
  id: string
  client_id: string
  modality_id: string | null
  membership_id: string | null
  client_package_id: string | null
  entry_type: CreditEntryType
  amount: number
  reason: string
  reference_key: string
  actor_user_id: string | null
  created_at: string
}

export interface CreditBalance {
  modality_id: string | null
  balance: number
}

export interface ProductOffer {
  id: string
  name: string
  description: string
  category: ProductCategory
  price_cents: number
  taxable: boolean
  active: boolean
  created_at: string
}

export interface CommerceCatalog {
  membership_plans: MembershipPlan[]
  package_offers: PackageOffer[]
  product_offers?: ProductOffer[]
}

export interface ClientCommerce {
  memberships: ClientMembership[]
  packages: ClientPackage[]
  credit_entries: CreditLedgerEntry[]
  balances: CreditBalance[]
}

export type InvoiceStatus =
  | 'open'
  | 'paid'
  | 'payment_failed'
  | 'void'
  | 'partially_refunded'
  | 'refunded'
export type InvoiceItemType = 'membership' | 'package' | 'product'
export type ProductCategory = 'retail' | 'add_on' | 'session'
export type PaymentProvider = 'stripe' | 'cash' | 'external'

export interface PaymentSettings {
  platform_configured: boolean
  publishable_key: string
  stripe_account_id: string | null
  charges_enabled: boolean
  demo_mode: boolean
}

export interface MessagingStatus {
  email_connected: boolean
  sms_connected: boolean
  sending_live: boolean
  outbox_running: boolean
  email_from: string
  sms_from: string
  briefing_hour: number
}

export interface MessagingTestResult {
  sent: boolean
  detail: string
}

export interface DemoCard {
  number: string
  exp_month: number
  exp_year: number
  cvc: string
}
export type PaymentStatus = 'pending' | 'succeeded' | 'failed' | 'canceled'
export type RefundStatus = 'pending' | 'succeeded' | 'failed'

export interface InvoiceLine {
  id: string
  item_type: InvoiceItemType
  membership_plan_id: string | null
  package_offer_id: string | null
  product_offer_id?: string | null
  description: string
  modality_id: string | null
  included_credits: number
  billing_interval: string | null
  valid_for_days: number | null
  quantity: number
  unit_amount_cents: number
  line_total_cents: number
}

export interface PaymentRecord {
  id: string
  provider: PaymentProvider
  status: PaymentStatus
  amount_cents: number
  provider_payment_id: string | null
  failure_message: string
  processed_at: string | null
  created_at: string
  client_secret: string | null
}

export interface RefundRecord {
  id: string
  payment_id: string
  status: RefundStatus
  amount_cents: number
  provider_refund_id: string | null
  reason: string
  failure_message: string
  processed_at: string | null
  created_at: string
}

export interface FinancialEventRecord {
  id: string
  subject: 'invoice' | 'payment' | 'refund'
  event_type: string
  detail: Record<string, unknown>
  created_at: string
}

export interface Invoice {
  id: string
  client_id: string
  location_id: string
  number: string
  status: InvoiceStatus
  currency: string
  subtotal_cents: number
  discount_cents?: number
  tax_cents: number
  total_cents: number
  amount_paid_cents: number
  amount_refunded_cents: number
  note: string
  created_at: string
  updated_at: string
  lines: InvoiceLine[]
  payments: PaymentRecord[]
  refunds: RefundRecord[]
  events: FinancialEventRecord[]
}

export interface DashboardMetric {
  label: string
  value: number
  detail: string
}

export interface BriefingAction {
  priority: number
  title: string
  why: string
  ask: string
}

export interface DailyBriefing {
  date: string
  today?: { sessions_booked: number; canceled: number; schedule: { time: string; client: string; service: string; status: string }[] }
  tomorrow?: { sessions_booked: number }
  yesterday?: { completed: number; no_shows: number; cancellations: number }
  revenue?: { yesterday: string; month_to_date: string; same_period_last_month: string; change_vs_last_month: string; memberships_sold_this_month: number; packages_sold_this_month: number; failed_payments_last_7_days: number }
  leads?: { new_last_7_days: number; open: number; follow_ups_overdue_count: number; new_not_contacted: number }
  retention?: { members_not_seen_21_days_count?: number; lapsed_regulars_count?: number; memberships_past_due?: string[]; packages_expiring_14_days?: string[] }
  operations?: { open_tasks?: number; overdue_tasks?: string[]; tasks_blocking_bookings?: string[]; rooms_not_available?: string[] }
  forms_waiting_for_review?: number
  unread_conversations?: number
  recommended_actions: BriefingAction[]
  alerts?: { level: 'high' | 'medium'; title: string; detail: string; ask: string }[]
}

export interface SetupStep {
  key: string
  title: string
  detail: string
  path: string
  done: boolean
}

export interface SetupStatus {
  organization_id: string
  steps: SetupStep[]
  complete: boolean
}

export interface StudioSignupResult {
  organization_id: string
  clerk_organization_id: string | null
  slug: string
}

export interface StaffPayRow {
  user_id: string
  name: string
  role: OrganizationRole
  sessions: number
  hours: number
  sales_cents: number
  hourly_rate_cents: number
  session_rate_cents: number
  commission_percent: number
  hourly_pay_cents: number
  session_pay_cents: number
  commission_cents: number
  total_pay_cents: number
  can_edit_rate: boolean
}

export interface StaffPayReport {
  start_date: string
  end_date: string
  staff: StaffPayRow[]
  total_sessions: number
  total_hours: number
  total_pay_cents: number
  note: string
}

export interface Dashboard {
  studio_name: string
  location_count: number
  metrics: DashboardMetric[]
  upcoming: Appointment[]
  staff_names: Record<string, string>
  resource_attention: Resource[]
}

export interface InsightsReport {
  start_date: string
  end_date: string
  selected_location_id: string | null
  locations: Array<{ id: string; name: string }>
  financial: {
    gross_revenue_cents: number
    refunds_cents: number
    net_revenue_cents: number
    successful_payments: number
  }
  appointments: {
    total: number
    completed: number
    canceled: number
    no_show: number
    completion_rate: number
    utilization_rate: number
  }
  clients: {
    clients_seen: number
    new_clients: number
    returning_clients: number
    returning_rate: number
  }
  memberships: {
    active_memberships: number
    estimated_monthly_recurring_cents: number
    outstanding_credits: number
  }
  communications: {
    outbound: number
    delivered: number
    failed: number
    delivery_rate: number
  }
  operations: {
    resources: number
    resources_needing_attention: number
    open_blocking_tasks: number
  }
  trend: Array<{
    date: string
    appointments: number
    completed: number
    net_revenue_cents: number
  }>
  resource_utilization: Array<{
    resource_id: string
    resource_name: string
    location_id: string
    location_name: string
    status: ResourceStatus
    reserved_minutes: number
    available_minutes: number
    utilization_rate: number
    open_tasks: number
  }>
  modality_performance: Array<{
    modality_id: string
    modality_name: string
    accent_color: string
    appointments: number
    completed: number
    completion_rate: number
  }>
}

export interface PublicStudio {
  name: string
  slug: string
  descriptor: string
  locations: Array<Pick<Location, 'id' | 'name' | 'slug' | 'timezone' | 'city' | 'region' | 'phone'> & {
    hours: Array<{ day_of_week: number; opens_at: string; closes_at: string; closed: boolean }>
  }>
  modalities: Array<Pick<Modality, 'id' | 'key' | 'name' | 'accent_color'>>
  services: Array<Pick<Service, 'id' | 'location_id' | 'modality_id' | 'name' | 'description' | 'duration_minutes' | 'price_cents'>>
  forms: Array<Pick<FormTemplate, 'id' | 'location_id' | 'modality_id' | 'name' | 'kind' | 'version' | 'body' | 'questions' | 'requires_signature' | 'required_before_booking' | 'valid_for_days'>>
  commerce: {
    membership_plans: Array<Pick<MembershipPlan, 'id' | 'modality_id' | 'name' | 'description' | 'price_cents' | 'billing_interval' | 'included_credits'>>
    package_offers: Array<Pick<PackageOffer, 'id' | 'modality_id' | 'name' | 'description' | 'price_cents' | 'included_credits' | 'valid_for_days'>>
  }
}

export interface PublicBookingContact {
  first_name: string
  last_name: string
  email: string
  phone: string
  postal_code: string
  date_of_birth: string | null
}

export interface PublicFormSubmission {
  template_id: string
  responses: Record<string, FormResponseValue>
  signed_name: string
}

export interface PublicBookingRequest {
  location_id: string
  service_id: string
  resource_id: string
  starts_at: string
  contact: PublicBookingContact
  form_submissions: PublicFormSubmission[]
  notes: string
  idempotency_key: string
}

export interface PublicBookingResult {
  appointment: Appointment
  outcome: 'confirmed' | 'pending_review'
  message: string
}

export interface ClientPortalProfile {
  id: string
  first_name: string
  last_name: string
  email: string
  phone: string
  date_of_birth: string | null
  home_location_id: string | null
}

export interface ClientPortalForms {
  templates: FormTemplate[]
  submissions: Array<{
    id: string
    template_id: string
    appointment_id: string | null
    template_version: number
    status: FormSubmissionStatus
    responses: Record<string, FormResponseValue>
    signed_name: string
    signed_at: string | null
    expires_at: string | null
    submitted_at: string
  }>
}

export interface ClientPortalCommerce {
  membership_plans: MembershipPlan[]
  package_offers: PackageOffer[]
  memberships: ClientMembership[]
  packages: ClientPackage[]
  balances: CreditBalance[]
}

export interface ClientPortalCatalog {
  membership_plans: MembershipPlan[]
  package_offers: PackageOffer[]
  card_payments: 'demo' | 'unavailable'
}

export interface ClientPortalInvoice {
  id: string
  number: string
  location_id: string
  status: InvoiceStatus
  currency: string
  total_cents: number
  amount_paid_cents: number
  amount_refunded_cents: number
  created_at: string
  lines: InvoiceLine[]
  payments: PaymentRecord[]
  refunds: RefundRecord[]
}

export type DocumentCategory = 'waiver' | 'agreement' | 'medical_clearance' | 'identification' | 'other'

export interface ClientDocument {
  id: string
  client_id: string
  category: DocumentCategory
  filename: string
  content_type: string
  size_bytes: number
  note: string
  uploaded_by_user_id: string | null
  created_at: string
}

export interface ApiContext {
  getToken?: () => Promise<string | null>
  developmentOrganization?: string
  developmentRole?: OrganizationRole
  developmentUser?: string
  studio?: string
  demoRole?: OrganizationRole
}

interface ApiRequestOptions {
  method?: 'GET' | 'POST' | 'PATCH' | 'PUT' | 'DELETE'
  body?: unknown
}

const API_URL = import.meta.env.VITE_API_URL ?? 'http://localhost:8000'

export async function apiRequest<T>(
  path: string,
  context: ApiContext,
  options: ApiRequestOptions = {},
): Promise<T> {
  const headers = await requestHeaders(context, options.body !== undefined)
  const response = await fetch(`${API_URL}${path}`, {
    method: options.method ?? 'GET',
    headers,
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
  })
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as { detail?: string } | null
    throw new Error(body?.detail ?? `Request failed with status ${response.status}`)
  }
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

export async function apiDownload(path: string, context: ApiContext): Promise<Blob> {
  const response = await fetch(`${API_URL}${path}`, { headers: await requestHeaders(context, false) })
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as { detail?: string } | null
    throw new Error(body?.detail ?? `Download failed with status ${response.status}`)
  }
  return response.blob()
}

async function requestHeaders(context: ApiContext, json: boolean): Promise<Headers> {
  const headers = new Headers({ Accept: 'application/json' })
  if (json) headers.set('Content-Type', 'application/json')
  if (context.getToken) {
    const token = await context.getToken()
    if (token) headers.set('Authorization', `Bearer ${token}`)
  } else if (context.developmentOrganization) {
    headers.set('X-Auvora-Dev-Organization', context.developmentOrganization)
    headers.set('X-Auvora-Dev-Role', context.developmentRole ?? 'owner')
    if (context.developmentUser) headers.set('X-Auvora-Dev-User', context.developmentUser)
  }
  if (context.studio) headers.set('X-Auvora-Studio', context.studio)
  if (context.demoRole) headers.set('X-Auvora-Demo-Role', context.demoRole)
  return headers
}

export async function publicApiRequest<T>(
  path: string,
  options: ApiRequestOptions = {},
): Promise<T> {
  return apiRequest<T>(path, {}, options)
}

export interface QuickBooksStatus {
  configured: boolean
  connected: boolean
  environment: string
  company_name: string
  connected_at: string | null
  sync_from: string | null
  last_sync_at: string | null
  last_error: string
  synced_sales: number
  synced_refunds: number
  synced_customers: number
  auto_sync: boolean
}

export interface QuickBooksSyncResult {
  customers: number
  sales_receipts: number
  refund_receipts: number
  remaining: boolean
  error: string
}
