"""API request and response contracts."""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .models import (
    AppointmentStatus,
    BillingInterval,
    ClientMembershipStatus,
    ClientStatus,
    CommunicationChannel,
    CommunicationDirection,
    CommunicationKind,
    CommunicationStatus,
    CreditEntryType,
    FinancialEventSubject,
    FormKind,
    FormSubmissionStatus,
    InvoiceItemType,
    InvoiceStatus,
    OrganizationRole,
    PaymentProvider,
    PaymentStatus,
    ProductCategory,
    RefundStatus,
    ResourceKind,
    ResourceStatus,
    ResourceTaskPriority,
    ResourceTaskStatus,
    ResourceTaskType,
    SafetyFlagSeverity,
)


class ApiModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class SessionResponse(ApiModel):
    organization_id: str
    organization_name: str
    organization_slug: str
    timezone: str
    role: OrganizationRole
    location_ids: list[str]
    all_locations: bool
    demo_available: bool = False


class LocationResponse(ApiModel):
    id: str
    name: str
    slug: str
    timezone: str
    city: str
    region: str
    phone: str
    sales_tax_rate_bps: int = 0
    active: bool


class LocationSalesTaxUpdate(BaseModel):
    sales_tax_rate_bps: int = Field(ge=0, le=3000)


class ModalityResponse(ApiModel):
    id: str
    key: str
    name: str
    accent_color: str
    active: bool


class ServiceResponse(ApiModel):
    id: str
    location_id: str
    modality_id: str
    name: str
    description: str
    duration_minutes: int
    setup_buffer_minutes: int
    turnaround_buffer_minutes: int
    price_cents: int
    requires_staff: bool
    active: bool
    total_block_minutes: int


class ServiceCreate(BaseModel):
    location_id: str
    modality_id: str
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    duration_minutes: int = Field(gt=0, le=1440)
    setup_buffer_minutes: int = Field(default=0, ge=0, le=1440)
    turnaround_buffer_minutes: int = Field(default=0, ge=0, le=1440)
    price_cents: int = Field(default=0, ge=0)
    requires_staff: bool = False
    resource_ids: list[str] = Field(min_length=1)


class ServiceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    duration_minutes: int | None = Field(default=None, gt=0, le=1440)
    setup_buffer_minutes: int | None = Field(default=None, ge=0, le=1440)
    turnaround_buffer_minutes: int | None = Field(default=None, ge=0, le=1440)
    price_cents: int | None = Field(default=None, ge=0)
    requires_staff: bool | None = None
    active: bool | None = None
    resource_ids: list[str] | None = Field(default=None, min_length=1)


class ResourceResponse(ApiModel):
    id: str
    location_id: str
    modality_id: str
    name: str
    kind: ResourceKind
    status: ResourceStatus
    capacity: int
    notes: str


class ResourceCreate(BaseModel):
    location_id: str
    modality_id: str
    name: str = Field(min_length=1, max_length=200)
    kind: ResourceKind = ResourceKind.ROOM
    status: ResourceStatus = ResourceStatus.AVAILABLE
    capacity: int = Field(default=1, gt=0, le=1000)
    notes: str = Field(default="", max_length=4000)


class ResourceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    kind: ResourceKind | None = None
    status: ResourceStatus | None = None
    capacity: int | None = Field(default=None, gt=0, le=1000)
    notes: str | None = Field(default=None, max_length=4000)


class ResourceTaskResponse(ApiModel):
    id: str
    location_id: str
    resource_id: str
    appointment_id: str | None
    task_type: ResourceTaskType
    status: ResourceTaskStatus
    priority: ResourceTaskPriority
    title: str
    instructions: str
    due_at: datetime | None
    blocks_booking: bool
    measurement_label: str
    measurement_unit: str
    acceptable_min: float | None
    acceptable_max: float | None
    measurement_value: float | None
    started_at: datetime | None
    completed_at: datetime | None
    completion_notes: str
    created_by_user_id: str | None
    completed_by_user_id: str | None
    created_at: datetime
    updated_at: datetime


class ResourceTaskCreate(BaseModel):
    resource_id: str
    appointment_id: str | None = None
    task_type: ResourceTaskType
    priority: ResourceTaskPriority = ResourceTaskPriority.ROUTINE
    title: str = Field(min_length=1, max_length=200)
    instructions: str = Field(default="", max_length=4000)
    due_at: datetime | None = None
    blocks_booking: bool = False
    measurement_label: str = Field(default="", max_length=120)
    measurement_unit: str = Field(default="", max_length=40)
    acceptable_min: float | None = None
    acceptable_max: float | None = None


class ResourceTaskUpdate(BaseModel):
    status: ResourceTaskStatus | None = None
    priority: ResourceTaskPriority | None = None
    title: str | None = Field(default=None, min_length=1, max_length=200)
    instructions: str | None = Field(default=None, max_length=4000)
    due_at: datetime | None = None
    blocks_booking: bool | None = None
    measurement_label: str | None = Field(default=None, max_length=120)
    measurement_unit: str | None = Field(default=None, max_length=40)
    acceptable_min: float | None = None
    acceptable_max: float | None = None
    measurement_value: float | None = None
    completion_notes: str | None = Field(default=None, max_length=4000)


class ClientResponse(ApiModel):
    id: str
    first_name: str
    last_name: str
    email: str
    phone: str
    postal_code: str = ""
    city: str = ""
    date_of_birth: date | None
    status: ClientStatus
    home_location_id: str | None
    notes: str
    created_at: datetime


class ClientCreate(BaseModel):
    first_name: str = Field(min_length=1, max_length=120)
    last_name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=320)
    phone: str = Field(default="", max_length=40)
    postal_code: str = Field(default="", max_length=20)
    city: str = Field(default="", max_length=120)
    date_of_birth: date | None = None
    home_location_id: str | None = None
    notes: str = Field(default="", max_length=4000)


class ClientUpdate(BaseModel):
    first_name: str | None = Field(default=None, min_length=1, max_length=120)
    last_name: str | None = Field(default=None, min_length=1, max_length=120)
    email: str | None = Field(default=None, min_length=3, max_length=320)
    phone: str | None = Field(default=None, max_length=40)
    postal_code: str | None = Field(default=None, max_length=20)
    city: str | None = Field(default=None, max_length=120)
    date_of_birth: date | None = None
    status: ClientStatus | None = None
    home_location_id: str | None = None
    notes: str | None = Field(default=None, max_length=4000)


class MembershipPlanCreate(BaseModel):
    modality_id: str | None = None
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    price_cents: int = Field(ge=0)
    billing_interval: BillingInterval
    included_credits: int = Field(default=0, ge=0, le=10000)


class MembershipPlanUpdate(BaseModel):
    active: bool


class MembershipPlanResponse(ApiModel):
    id: str
    modality_id: str | None
    name: str
    description: str
    price_cents: int
    billing_interval: BillingInterval
    included_credits: int
    active: bool
    created_at: datetime


class ClientMembershipCreate(BaseModel):
    plan_id: str
    starts_on: date = Field(default_factory=date.today)
    renews_on: date | None = None


class ClientMembershipUpdate(BaseModel):
    status: ClientMembershipStatus
    reason: str = Field(min_length=1, max_length=4000)
    ends_on: date | None = None


class ClientMembershipResponse(ApiModel):
    id: str
    client_id: str
    plan_id: str
    status: ClientMembershipStatus
    starts_on: date
    renews_on: date | None
    ends_on: date | None
    status_reason: str
    created_at: datetime


class PackageOfferCreate(BaseModel):
    modality_id: str | None = None
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    price_cents: int = Field(ge=0)
    included_credits: int = Field(gt=0, le=10000)
    valid_for_days: int = Field(gt=0, le=3650)


class PackageOfferUpdate(BaseModel):
    active: bool


class PackageOfferResponse(ApiModel):
    id: str
    modality_id: str | None
    name: str
    description: str
    price_cents: int
    included_credits: int
    valid_for_days: int
    active: bool
    created_at: datetime


class ClientPackageCreate(BaseModel):
    package_offer_id: str
    note: str = Field(min_length=1, max_length=4000)
    reference_key: str = Field(min_length=1, max_length=120)


class ClientPackageResponse(ApiModel):
    id: str
    client_id: str
    package_offer_id: str
    credits_granted: int
    issued_at: datetime
    expires_at: datetime
    note: str


class CreditAdjustmentCreate(BaseModel):
    amount: int = Field(ge=-10000, le=10000)
    modality_id: str | None = None
    reason: str = Field(min_length=1, max_length=4000)
    reference_key: str = Field(min_length=1, max_length=120)


class CreditLedgerEntryResponse(ApiModel):
    id: str
    client_id: str
    modality_id: str | None
    membership_id: str | None
    client_package_id: str | None
    entry_type: CreditEntryType
    amount: int
    reason: str
    reference_key: str
    actor_user_id: str | None
    created_at: datetime


class CreditBalance(BaseModel):
    modality_id: str | None
    balance: int


class ProductOfferCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    category: ProductCategory
    price_cents: int = Field(ge=0, le=10_000_000)
    taxable: bool = True


class ProductOfferUpdate(BaseModel):
    active: bool | None = None
    price_cents: int | None = Field(default=None, ge=0, le=10_000_000)
    taxable: bool | None = None


class ProductOfferResponse(ApiModel):
    id: str
    name: str
    description: str
    category: ProductCategory
    price_cents: int
    taxable: bool
    active: bool
    created_at: datetime


class CommerceCatalogResponse(BaseModel):
    membership_plans: list[MembershipPlanResponse]
    package_offers: list[PackageOfferResponse]
    product_offers: list[ProductOfferResponse] = []


class ClientCommerceResponse(BaseModel):
    memberships: list[ClientMembershipResponse]
    packages: list[ClientPackageResponse]
    credit_entries: list[CreditLedgerEntryResponse]
    balances: list[CreditBalance]


class InvoiceCreate(BaseModel):
    location_id: str
    item_type: InvoiceItemType
    item_id: str
    tax_cents: int = Field(default=0, ge=0, le=1000000)
    note: str = Field(default="", max_length=4000)
    idempotency_key: str = Field(min_length=1, max_length=120)


class SaleItem(BaseModel):
    item_type: InvoiceItemType
    item_id: str = Field(min_length=1, max_length=64)
    quantity: int = Field(default=1, ge=1, le=99)


class SaleCreate(BaseModel):
    location_id: str
    items: list[SaleItem] = Field(min_length=1, max_length=30)
    discount_cents: int = Field(default=0, ge=0, le=10_000_000)
    discount_reason: str = Field(default="", max_length=200)
    note: str = Field(default="", max_length=4000)
    idempotency_key: str = Field(min_length=1, max_length=120)


class ReceiptResponse(BaseModel):
    status: str
    recipient: str | None
    reason: str | None = None


class InvoiceLineResponse(ApiModel):
    id: str
    item_type: InvoiceItemType
    membership_plan_id: str | None
    package_offer_id: str | None
    product_offer_id: str | None = None
    description: str
    modality_id: str | None
    included_credits: int
    billing_interval: str | None
    valid_for_days: int | None
    quantity: int
    unit_amount_cents: int
    line_total_cents: int


class DemoCardDetails(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    number: str = Field(min_length=12, max_length=23)
    exp_month: int = Field(ge=1, le=12)
    exp_year: int = Field(ge=2000, le=2100)
    cvc: str = Field(pattern=r"^\d{3,4}$")


class PaymentCreate(BaseModel):
    provider: PaymentProvider
    idempotency_key: str = Field(min_length=1, max_length=120)
    external_reference: str | None = Field(default=None, min_length=1, max_length=200)
    demo_card: DemoCardDetails | None = None


class PaymentResponse(ApiModel):
    id: str
    invoice_id: str
    provider: PaymentProvider
    status: PaymentStatus
    amount_cents: int
    provider_payment_id: str | None
    failure_message: str
    processed_at: datetime | None
    created_at: datetime
    client_secret: str | None = None


class RefundCreate(BaseModel):
    amount_cents: int = Field(gt=0, le=100000000)
    reason: str = Field(min_length=1, max_length=4000)
    idempotency_key: str = Field(min_length=1, max_length=120)


class RefundResponse(ApiModel):
    id: str
    invoice_id: str
    payment_id: str
    status: RefundStatus
    amount_cents: int
    provider_refund_id: str | None
    reason: str
    failure_message: str
    processed_at: datetime | None
    created_at: datetime


class FinancialEventResponse(ApiModel):
    id: str
    invoice_id: str
    payment_id: str | None
    refund_id: str | None
    subject: FinancialEventSubject
    event_type: str
    detail: str
    created_at: datetime


class InvoiceResponse(ApiModel):
    id: str
    number: str
    client_id: str
    location_id: str
    status: InvoiceStatus
    currency: str
    subtotal_cents: int
    discount_cents: int = 0
    tax_cents: int
    total_cents: int
    amount_paid_cents: int
    amount_refunded_cents: int
    note: str
    created_at: datetime
    updated_at: datetime
    lines: list[InvoiceLineResponse]
    payments: list[PaymentResponse]
    refunds: list[RefundResponse]
    events: list[FinancialEventResponse]


class StripeWebhookResponse(BaseModel):
    received: bool


class FormQuestion(BaseModel):
    key: str = Field(min_length=1, max_length=120)
    label: str = Field(min_length=1, max_length=500)
    type: str = Field(pattern="^(boolean|text)$")
    required: bool = True


class FormTemplateCreate(BaseModel):
    location_id: str | None = None
    modality_id: str | None = None
    name: str = Field(min_length=1, max_length=200)
    kind: FormKind
    body: str = Field(default="", max_length=10000)
    questions: list[FormQuestion] = Field(default_factory=list)
    requires_signature: bool = False
    required_before_booking: bool = False
    valid_for_days: int | None = Field(default=None, gt=0, le=3650)


class FormTemplateUpdate(BaseModel):
    body: str | None = Field(default=None, max_length=10000)
    questions: list[FormQuestion] | None = None
    requires_signature: bool | None = None
    active: bool | None = None
    required_before_booking: bool | None = None
    valid_for_days: int | None = Field(default=None, gt=0, le=3650)


class FormTemplateResponse(ApiModel):
    id: str
    location_id: str | None
    modality_id: str | None
    name: str
    kind: FormKind
    version: int
    body: str
    questions: list[FormQuestion]
    requires_signature: bool
    required_before_booking: bool
    valid_for_days: int | None
    active: bool
    created_at: datetime


FormResponseValue = bool | str


class FormSubmissionCreate(BaseModel):
    template_id: str
    appointment_id: str | None = None
    responses: dict[str, FormResponseValue] = Field(default_factory=dict)
    signed_name: str = Field(default="", max_length=200)


class FormSubmissionReview(BaseModel):
    status: FormSubmissionStatus
    review_notes: str = Field(default="", max_length=4000)


class FormSubmissionResponse(ApiModel):
    id: str
    client_id: str
    template_id: str
    appointment_id: str | None
    template_version: int
    status: FormSubmissionStatus
    responses: dict[str, FormResponseValue]
    signed_name: str
    signed_at: datetime | None
    expires_at: datetime | None
    submitted_at: datetime
    reviewed_by_user_id: str | None
    reviewed_at: datetime | None
    review_notes: str


class SafetyFlagCreate(BaseModel):
    modality_id: str | None = None
    severity: SafetyFlagSeverity
    reason: str = Field(min_length=1, max_length=4000)
    expires_at: datetime | None = None


class SafetyFlagUpdate(BaseModel):
    active: bool | None = None
    severity: SafetyFlagSeverity | None = None
    reason: str | None = Field(default=None, min_length=1, max_length=4000)
    expires_at: datetime | None = None


class SafetyFlagResponse(ApiModel):
    id: str
    client_id: str
    modality_id: str | None
    severity: SafetyFlagSeverity
    reason: str
    active: bool
    expires_at: datetime | None
    created_by_user_id: str | None
    created_at: datetime


class ClientSafetyResponse(BaseModel):
    templates: list[FormTemplateResponse]
    submissions: list[FormSubmissionResponse]
    flags: list[SafetyFlagResponse]


class EligibilityResponse(BaseModel):
    client_id: str
    service_id: str
    eligible: bool
    blocking_reasons: list[str]
    warnings: list[str]
    missing_template_ids: list[str]


class AppointmentResponse(ApiModel):
    id: str
    location_id: str
    client_id: str
    service_id: str
    starts_at: datetime
    ends_at: datetime
    status: AppointmentStatus
    source: str
    notes: str
    staff_user_id: str | None = None


class AppointmentCreate(BaseModel):
    location_id: str
    staff_user_id: str | None = Field(
        default=None, description="Team member user_id running the session (optional)"
    )
    client_id: str
    service_id: str
    resource_id: str
    starts_at: datetime
    notes: str = Field(default="", max_length=4000)


class AppointmentStaffUpdate(BaseModel):
    staff_user_id: str | None = None


class AppointmentStatusUpdate(BaseModel):
    status: AppointmentStatus


class AvailabilitySlot(BaseModel):
    starts_at: datetime
    ends_at: datetime
    resource_ids: list[str]


class AvailabilityResponse(BaseModel):
    location_id: str
    service_id: str
    date: date
    timezone: str
    slots: list[AvailabilitySlot]


class PublicLocationHoursResponse(BaseModel):
    day_of_week: int
    opens_at: time
    closes_at: time
    closed: bool


class PublicLocationResponse(BaseModel):
    id: str
    name: str
    slug: str
    timezone: str
    city: str
    region: str
    phone: str
    hours: list[PublicLocationHoursResponse]


class PublicModalityResponse(BaseModel):
    id: str
    key: str
    name: str
    accent_color: str


class PublicServiceResponse(BaseModel):
    id: str
    location_id: str
    modality_id: str
    name: str
    description: str
    duration_minutes: int
    price_cents: int


class PublicFormTemplateResponse(BaseModel):
    id: str
    location_id: str | None
    modality_id: str | None
    name: str
    kind: FormKind
    version: int
    body: str
    questions: list[FormQuestion]
    requires_signature: bool
    required_before_booking: bool
    valid_for_days: int | None


class PublicMembershipPlanResponse(BaseModel):
    id: str
    modality_id: str | None
    name: str
    description: str
    price_cents: int
    billing_interval: BillingInterval
    included_credits: int


class PublicPackageOfferResponse(BaseModel):
    id: str
    modality_id: str | None
    name: str
    description: str
    price_cents: int
    included_credits: int
    valid_for_days: int


class PublicCommerceCatalogResponse(BaseModel):
    membership_plans: list[PublicMembershipPlanResponse]
    package_offers: list[PublicPackageOfferResponse]


class PublicStudioResponse(BaseModel):
    name: str
    slug: str
    descriptor: str
    locations: list[PublicLocationResponse]
    modalities: list[PublicModalityResponse]
    services: list[PublicServiceResponse]
    forms: list[PublicFormTemplateResponse]
    commerce: PublicCommerceCatalogResponse


class PublicBookingContact(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    first_name: str = Field(min_length=1, max_length=120)
    last_name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=320)
    phone: str = Field(default="", max_length=40)
    postal_code: str = Field(default="", max_length=20)
    date_of_birth: date | None = None


class PublicFormSubmission(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_id: str
    responses: dict[str, FormResponseValue] = Field(default_factory=dict)
    signed_name: str = Field(default="", max_length=200)


class PublicBookingCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    location_id: str
    service_id: str
    resource_id: str
    starts_at: datetime
    contact: PublicBookingContact
    form_submissions: list[PublicFormSubmission] = Field(default_factory=list)
    notes: str = Field(default="", max_length=1000)
    idempotency_key: str = Field(min_length=8, max_length=120)


class PublicBookingResponse(BaseModel):
    appointment: AppointmentResponse
    outcome: str = Field(pattern="^(confirmed|pending_review)$")
    message: str


class ClientPortalProfileResponse(BaseModel):
    id: str
    first_name: str
    last_name: str
    email: str
    phone: str
    date_of_birth: date | None
    home_location_id: str | None


class ClientPortalAppointmentCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    location_id: str
    service_id: str
    resource_id: str
    starts_at: datetime
    notes: str = Field(default="", max_length=1000)
    idempotency_key: str = Field(min_length=8, max_length=120)


class ClientPortalFormSubmissionResponse(BaseModel):
    id: str
    template_id: str
    appointment_id: str | None
    template_version: int
    status: FormSubmissionStatus
    responses: dict[str, FormResponseValue]
    signed_name: str
    signed_at: datetime | None
    expires_at: datetime | None
    submitted_at: datetime


class ClientPortalFormsResponse(BaseModel):
    templates: list[FormTemplateResponse]
    submissions: list[ClientPortalFormSubmissionResponse]


class ClientPortalCommerceResponse(BaseModel):
    membership_plans: list[MembershipPlanResponse]
    package_offers: list[PackageOfferResponse]
    memberships: list[ClientMembershipResponse]
    packages: list[ClientPackageResponse]
    balances: list[CreditBalance]


class ClientPortalInvoiceResponse(BaseModel):
    id: str
    number: str
    location_id: str
    status: InvoiceStatus
    currency: str
    total_cents: int
    amount_paid_cents: int
    amount_refunded_cents: int
    created_at: datetime
    lines: list[InvoiceLineResponse]
    payments: list[PaymentResponse]
    refunds: list[RefundResponse]


class DashboardMetric(BaseModel):
    label: str
    value: int
    detail: str


class DashboardResponse(BaseModel):
    studio_name: str
    location_count: int
    metrics: list[DashboardMetric]
    upcoming: list[AppointmentResponse]
    resource_attention: list[ResourceResponse]
    staff_names: dict[str, str] = Field(default_factory=dict)


class ReportLocation(BaseModel):
    id: str
    name: str


class ReportFinancialSummary(BaseModel):
    gross_revenue_cents: int
    refunds_cents: int
    net_revenue_cents: int
    successful_payments: int


class ReportAppointmentSummary(BaseModel):
    total: int
    completed: int
    canceled: int
    no_show: int
    completion_rate: float
    utilization_rate: float


class ReportClientSummary(BaseModel):
    clients_seen: int
    new_clients: int
    returning_clients: int
    returning_rate: float


class ReportMembershipSummary(BaseModel):
    active_memberships: int
    estimated_monthly_recurring_cents: int
    outstanding_credits: int


class ReportCommunicationSummary(BaseModel):
    outbound: int
    delivered: int
    failed: int
    delivery_rate: float


class ReportOperationsSummary(BaseModel):
    resources: int
    resources_needing_attention: int
    open_blocking_tasks: int


class ReportTrendPoint(BaseModel):
    date: date
    appointments: int
    completed: int
    net_revenue_cents: int


class ReportResourceUtilization(BaseModel):
    resource_id: str
    resource_name: str
    location_id: str
    location_name: str
    status: ResourceStatus
    reserved_minutes: int
    available_minutes: int
    utilization_rate: float
    open_tasks: int


class ReportModalityPerformance(BaseModel):
    modality_id: str
    modality_name: str
    accent_color: str
    appointments: int
    completed: int
    completion_rate: float


class InsightsReportResponse(BaseModel):
    start_date: date
    end_date: date
    selected_location_id: str | None
    locations: list[ReportLocation]
    financial: ReportFinancialSummary
    appointments: ReportAppointmentSummary
    clients: ReportClientSummary
    memberships: ReportMembershipSummary
    communications: ReportCommunicationSummary
    operations: ReportOperationsSummary
    trend: list[ReportTrendPoint]
    resource_utilization: list[ReportResourceUtilization]
    modality_performance: list[ReportModalityPerformance]


class CommunicationPreferenceResponse(ApiModel):
    client_id: str
    email_enabled: bool
    sms_enabled: bool
    marketing_email_opt_in: bool
    marketing_sms_opt_in: bool
    email_opted_out_at: datetime | None
    sms_opted_out_at: datetime | None
    updated_at: datetime


class CommunicationPreferenceUpdate(BaseModel):
    email_enabled: bool
    sms_enabled: bool
    marketing_email_opt_in: bool = False
    marketing_sms_opt_in: bool = False
    expected_updated_at: datetime | None = None


class CommunicationTemplateResponse(ApiModel):
    id: str
    location_id: str | None
    key: str
    name: str
    channel: CommunicationChannel
    kind: CommunicationKind
    subject: str
    body: str
    marketing: bool
    active: bool
    updated_at: datetime


class CommunicationTemplateCreate(BaseModel):
    location_id: str | None = None
    key: str = Field(min_length=1, max_length=120, pattern=r"^[a-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=200)
    channel: CommunicationChannel
    kind: CommunicationKind
    subject: str = Field(default="", max_length=200)
    body: str = Field(min_length=1, max_length=10000)
    marketing: bool = False
    active: bool = True


class CommunicationTemplateUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    subject: str | None = Field(default=None, max_length=200)
    body: str | None = Field(default=None, min_length=1, max_length=10000)
    marketing: bool | None = None
    active: bool | None = None


class CommunicationMessageResponse(ApiModel):
    id: str
    thread_id: str
    client_id: str
    appointment_id: str | None
    template_id: str | None
    direction: CommunicationDirection
    channel: CommunicationChannel
    kind: CommunicationKind
    status: CommunicationStatus
    marketing: bool
    subject: str
    body: str
    recipient: str
    scheduled_for: datetime
    sent_at: datetime | None
    delivered_at: datetime | None
    attempt_count: int
    last_error: str
    provider_message_id: str | None = None
    created_at: datetime


class CommunicationThreadSummary(BaseModel):
    id: str
    client_id: str
    client_name: str
    location_id: str
    subject: str
    closed: bool
    unread_count: int
    last_message_at: datetime | None
    last_message_preview: str
    last_message_status: CommunicationStatus | None
    preference: CommunicationPreferenceResponse


class CommunicationThreadResponse(CommunicationThreadSummary):
    messages: list[CommunicationMessageResponse]


class CommunicationThreadUpdate(BaseModel):
    closed: bool | None = None
    mark_read: bool = False


class ManualCommunicationCreate(BaseModel):
    client_id: str
    location_id: str
    channel: CommunicationChannel
    subject: str = Field(default="", max_length=200)
    body: str = Field(min_length=1, max_length=10000)
    template_id: str | None = None
    marketing: bool = False
    appointment_id: str | None = None


class CommunicationAutomationResponse(BaseModel):
    queued: int
    suppressed: int
    duplicates: int


class CommunicationDispatchResponse(BaseModel):
    sent: int
    failed: int


class AssistantChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=8000)


class AssistantChatRequest(BaseModel):
    messages: list[AssistantChatMessage] = Field(min_length=1, max_length=40)


class AssistantAction(BaseModel):
    tool: str
    summary: str
    ok: bool
    status: Literal["done", "failed", "needs_confirmation"] = "done"
    arguments: dict[str, Any] | None = None


class AssistantConfirmRequest(BaseModel):
    tool: str = Field(min_length=1, max_length=80)
    arguments: dict[str, Any]


class AssistantCapabilities(BaseModel):
    role: str
    tools: list[str]


class AssistantChatResponse(BaseModel):
    reply: str
    actions: list[AssistantAction]


class ClientPortalCatalogResponse(BaseModel):
    membership_plans: list[MembershipPlanResponse]
    package_offers: list[PackageOfferResponse]
    card_payments: Literal["demo", "unavailable"]


class ClientPortalPurchaseCreate(BaseModel):
    location_id: str = Field(min_length=1, max_length=64)
    item_type: InvoiceItemType
    item_id: str = Field(min_length=1, max_length=64)
    idempotency_key: str = Field(min_length=1, max_length=80)
    card: DemoCardDetails


class ClientPortalInvoicePayment(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=80)
    card: DemoCardDetails
