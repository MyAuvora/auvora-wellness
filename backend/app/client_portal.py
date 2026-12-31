"""Authenticated client-scoped portal APIs."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import TypeAdapter
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .audit import record_system_audit_event
from .authorization import Permission
from .billing import (
    BillingError,
    card_payments_demo_mode,
    create_invoice,
    create_payment,
    get_invoice_response,
    validate_demo_card,
)
from .booking import create_customer_appointment
from .customer_forms import QUESTION_ADAPTER, create_customer_form_submission
from .database import TenantSession
from .dependencies import Principal, get_db, require_permission
from .models import (
    Appointment,
    AppointmentResource,
    AppointmentStatus,
    Client,
    ClientFormSubmission,
    ClientMembership,
    ClientPackage,
    CreditLedgerEntry,
    FormTemplate,
    Invoice,
    InvoiceStatus,
    Location,
    MembershipPlan,
    PackageOffer,
    PaymentProvider,
)
from .payments import get_stripe_gateway
from .schemas import (
    AppointmentCreate,
    AppointmentResponse,
    ClientMembershipResponse,
    ClientPackageResponse,
    ClientPortalAppointmentCreate,
    ClientPortalCatalogResponse,
    ClientPortalCommerceResponse,
    ClientPortalFormsResponse,
    ClientPortalFormSubmissionResponse,
    ClientPortalInvoicePayment,
    ClientPortalInvoiceResponse,
    ClientPortalProfileResponse,
    ClientPortalPurchaseCreate,
    CreditBalance,
    DemoCardDetails,
    FormResponseValue,
    FormTemplateResponse,
    InvoiceCreate,
    InvoiceResponse,
    MembershipPlanResponse,
    PackageOfferResponse,
    PaymentCreate,
    PublicFormSubmission,
)

router = APIRouter(prefix="/api/v1/client-portal", tags=["client-portal"])
RESPONSE_ADAPTER = TypeAdapter(dict[str, FormResponseValue])


def _client_principal(
    principal: Annotated[Principal, Depends(require_permission(Permission.CLIENT_PORTAL))],
) -> Principal:
    if principal.client_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Signed-in account is not linked to a client profile",
        )
    return principal


def _form_response(template: FormTemplate) -> FormTemplateResponse:
    return FormTemplateResponse(
        id=template.id,
        location_id=template.location_id,
        modality_id=template.modality_id,
        name=template.name,
        kind=template.kind,
        version=template.version,
        body=template.body,
        questions=QUESTION_ADAPTER.validate_json(template.questions),
        requires_signature=template.requires_signature,
        required_before_booking=template.required_before_booking,
        valid_for_days=template.valid_for_days,
        active=template.active,
        created_at=template.created_at,
    )


def _submission_response(
    submission: ClientFormSubmission,
) -> ClientPortalFormSubmissionResponse:
    return ClientPortalFormSubmissionResponse(
        id=submission.id,
        template_id=submission.template_id,
        appointment_id=submission.appointment_id,
        template_version=submission.template_version,
        status=submission.status,
        responses=RESPONSE_ADAPTER.validate_json(submission.responses),
        signed_name=submission.signed_name,
        signed_at=submission.signed_at,
        expires_at=submission.expires_at,
        submitted_at=submission.submitted_at,
    )


@router.get("/profile", response_model=ClientPortalProfileResponse)
def get_profile(
    principal: Annotated[Principal, Depends(_client_principal)],
    database: Annotated[TenantSession, Depends(get_db)],
) -> ClientPortalProfileResponse:
    client = database.get(Client, principal.client_id)
    if client is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client not found")
    return ClientPortalProfileResponse(
        id=client.id,
        first_name=client.first_name,
        last_name=client.last_name,
        email=client.email,
        phone=client.phone,
        date_of_birth=client.date_of_birth,
        home_location_id=client.home_location_id,
    )


@router.get("/appointments", response_model=list[AppointmentResponse])
def get_appointments(
    principal: Annotated[Principal, Depends(_client_principal)],
    database: Annotated[TenantSession, Depends(get_db)],
) -> list[Appointment]:
    return list(
        database.execute(
            select(Appointment)
            .where(Appointment.client_id == principal.client_id)
            .order_by(Appointment.starts_at.desc())
        ).scalars()
    )


@router.post(
    "/appointments",
    response_model=AppointmentResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_portal_appointment(
    request: ClientPortalAppointmentCreate,
    principal: Annotated[Principal, Depends(_client_principal)],
    database: Annotated[TenantSession, Depends(get_db)],
) -> Appointment:
    appointment_request = AppointmentCreate(
        location_id=request.location_id,
        client_id=principal.client_id,
        service_id=request.service_id,
        resource_id=request.resource_id,
        starts_at=request.starts_at,
        notes=request.notes.strip(),
    )
    try:
        return create_customer_appointment(
            database,
            organization_id=principal.organization_id,
            request=appointment_request,
            appointment_status=AppointmentStatus.CONFIRMED,
            source="client_portal",
            actor_user_id=principal.user_id,
            booking_idempotency_key=request.idempotency_key.strip(),
            require_eligibility=True,
        )
    except IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The selected time is no longer available",
        ) from exc


@router.post("/appointments/{appointment_id}/cancel", response_model=AppointmentResponse)
def cancel_portal_appointment(
    appointment_id: str,
    principal: Annotated[Principal, Depends(_client_principal)],
    database: Annotated[TenantSession, Depends(get_db)],
) -> Appointment:
    appointment = database.execute(
        select(Appointment).where(
            Appointment.id == appointment_id,
            Appointment.client_id == principal.client_id,
        )
    ).scalar_one_or_none()
    if appointment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Appointment not found")
    if appointment.status not in {AppointmentStatus.CONFIRMED, AppointmentStatus.HELD}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This appointment can no longer be canceled online",
        )
    appointment.status = AppointmentStatus.CANCELED
    reservations = list(
        database.execute(
            select(AppointmentResource).where(AppointmentResource.appointment_id == appointment.id)
        ).scalars()
    )
    for reservation in reservations:
        database.delete(reservation)
    record_system_audit_event(
        database,
        organization_id=principal.organization_id,
        actor="client_portal",
        action="appointment.status.update",
        entity_type="appointment",
        entity_id=appointment.id,
        detail={"from": "confirmed_or_held", "to": "canceled"},
    )
    database.flush()
    return appointment


@router.get("/forms", response_model=ClientPortalFormsResponse)
def get_forms(
    principal: Annotated[Principal, Depends(_client_principal)],
    database: Annotated[TenantSession, Depends(get_db)],
) -> ClientPortalFormsResponse:
    templates = list(
        database.execute(
            select(FormTemplate)
            .where(FormTemplate.active.is_(True))
            .order_by(FormTemplate.required_before_booking.desc(), FormTemplate.name)
        ).scalars()
    )
    submissions = list(
        database.execute(
            select(ClientFormSubmission)
            .where(ClientFormSubmission.client_id == principal.client_id)
            .order_by(ClientFormSubmission.submitted_at.desc())
        ).scalars()
    )
    return ClientPortalFormsResponse(
        templates=[_form_response(template) for template in templates],
        submissions=[_submission_response(submission) for submission in submissions],
    )


@router.post(
    "/forms",
    response_model=ClientPortalFormSubmissionResponse,
    status_code=status.HTTP_201_CREATED,
)
def submit_form(
    request: PublicFormSubmission,
    principal: Annotated[Principal, Depends(_client_principal)],
    database: Annotated[TenantSession, Depends(get_db)],
) -> ClientPortalFormSubmissionResponse:
    template = database.execute(
        select(FormTemplate).where(
            FormTemplate.id == request.template_id,
            FormTemplate.active.is_(True),
        )
    ).scalar_one_or_none()
    if template is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Form not found")
    assert principal.client_id is not None
    submission = create_customer_form_submission(
        database,
        organization_id=principal.organization_id,
        client_id=principal.client_id,
        template=template,
        request=request,
        actor="client_portal",
    )
    return _submission_response(submission)


@router.get("/commerce", response_model=ClientPortalCommerceResponse)
def get_commerce(
    principal: Annotated[Principal, Depends(_client_principal)],
    database: Annotated[TenantSession, Depends(get_db)],
) -> ClientPortalCommerceResponse:
    memberships = list(
        database.execute(
            select(ClientMembership)
            .where(ClientMembership.client_id == principal.client_id)
            .order_by(ClientMembership.created_at.desc())
        ).scalars()
    )
    packages = list(
        database.execute(
            select(ClientPackage)
            .where(ClientPackage.client_id == principal.client_id)
            .order_by(ClientPackage.issued_at.desc())
        ).scalars()
    )
    membership_plan_ids = {membership.plan_id for membership in memberships}
    package_offer_ids = {package.package_offer_id for package in packages}
    membership_plans = (
        list(
            database.execute(
                select(MembershipPlan)
                .where(MembershipPlan.id.in_(membership_plan_ids))
                .order_by(MembershipPlan.name)
            ).scalars()
        )
        if membership_plan_ids
        else []
    )
    package_offers = (
        list(
            database.execute(
                select(PackageOffer)
                .where(PackageOffer.id.in_(package_offer_ids))
                .order_by(PackageOffer.name)
            ).scalars()
        )
        if package_offer_ids
        else []
    )
    entries = list(
        database.execute(
            select(CreditLedgerEntry).where(CreditLedgerEntry.client_id == principal.client_id)
        ).scalars()
    )
    balances_by_modality: dict[str | None, int] = {}
    for entry in entries:
        balances_by_modality[entry.modality_id] = (
            balances_by_modality.get(entry.modality_id, 0) + entry.amount
        )
    balances = [
        CreditBalance(modality_id=modality_id, balance=balance)
        for modality_id, balance in sorted(
            balances_by_modality.items(), key=lambda item: (item[0] is not None, item[0] or "")
        )
    ]
    return ClientPortalCommerceResponse(
        membership_plans=[MembershipPlanResponse.model_validate(item) for item in membership_plans],
        package_offers=[PackageOfferResponse.model_validate(item) for item in package_offers],
        memberships=[ClientMembershipResponse.model_validate(item) for item in memberships],
        packages=[ClientPackageResponse.model_validate(item) for item in packages],
        balances=balances,
    )


def _portal_invoice(detailed: InvoiceResponse) -> ClientPortalInvoiceResponse:
    return ClientPortalInvoiceResponse(
        id=detailed.id,
        number=detailed.number,
        location_id=detailed.location_id,
        status=detailed.status,
        currency=detailed.currency,
        total_cents=detailed.total_cents,
        amount_paid_cents=detailed.amount_paid_cents,
        amount_refunded_cents=detailed.amount_refunded_cents,
        created_at=detailed.created_at,
        lines=detailed.lines,
        payments=detailed.payments,
        refunds=detailed.refunds,
    )


@router.get("/invoices", response_model=list[ClientPortalInvoiceResponse])
def get_invoices(
    principal: Annotated[Principal, Depends(_client_principal)],
    database: Annotated[TenantSession, Depends(get_db)],
) -> list[ClientPortalInvoiceResponse]:
    invoices = database.execute(
        select(Invoice)
        .where(Invoice.client_id == principal.client_id)
        .order_by(Invoice.created_at.desc())
    ).scalars()
    return [_portal_invoice(get_invoice_response(database, invoice)) for invoice in invoices]


@router.get("/catalog", response_model=ClientPortalCatalogResponse)
def get_catalog(
    principal: Annotated[Principal, Depends(_client_principal)],
    database: Annotated[TenantSession, Depends(get_db)],
) -> ClientPortalCatalogResponse:
    plans = database.execute(
        select(MembershipPlan)
        .where(MembershipPlan.active.is_(True))
        .order_by(MembershipPlan.price_cents, MembershipPlan.name)
    ).scalars()
    offers = database.execute(
        select(PackageOffer)
        .where(PackageOffer.active.is_(True))
        .order_by(PackageOffer.price_cents, PackageOffer.name)
    ).scalars()
    return ClientPortalCatalogResponse(
        membership_plans=[MembershipPlanResponse.model_validate(item) for item in plans],
        package_offers=[PackageOfferResponse.model_validate(item) for item in offers],
        card_payments="demo" if card_payments_demo_mode() else "unavailable",
    )


def _require_online_card_payments() -> None:
    if not card_payments_demo_mode():
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Online card payments are not available for this studio yet",
        )


def _pay_with_card(
    database: TenantSession,
    principal: Principal,
    invoice: Invoice,
    idempotency_key: str,
    card: DemoCardDetails,
) -> ClientPortalInvoiceResponse:
    result = create_payment(
        database,
        principal,
        invoice,
        PaymentCreate(
            provider=PaymentProvider.STRIPE,
            idempotency_key=f"portal:{principal.client_id}:{idempotency_key}",
            demo_card=card,
        ),
        get_stripe_gateway(),
    )
    return _portal_invoice(result.invoice)


@router.post("/purchases", response_model=ClientPortalInvoiceResponse, status_code=201)
def create_purchase(
    request: ClientPortalPurchaseCreate,
    principal: Annotated[Principal, Depends(_client_principal)],
    database: Annotated[TenantSession, Depends(get_db)],
) -> ClientPortalInvoiceResponse:
    _require_online_card_payments()
    location = database.get(Location, request.location_id)
    if location is None or not location.active:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Location not found")
    client = database.get(Client, principal.client_id)
    if client is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Client not found")
    try:
        validate_demo_card(request.card)
        invoice_response = create_invoice(
            database,
            principal,
            client,
            InvoiceCreate(
                location_id=location.id,
                item_type=request.item_type,
                item_id=request.item_id,
                note="Client portal purchase",
                idempotency_key=f"portal:{client.id}:{request.idempotency_key}",
            ),
        )
        invoice = database.get(Invoice, invoice_response.id)
        if invoice is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Invoice not found")
        if invoice.status is InvoiceStatus.PAID:
            return _portal_invoice(get_invoice_response(database, invoice))
        return _pay_with_card(
            database, principal, invoice, f"{request.idempotency_key}:payment", request.card
        )
    except BillingError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc


@router.post(
    "/invoices/{invoice_id}/payments",
    response_model=ClientPortalInvoiceResponse,
    status_code=201,
)
def pay_invoice(
    invoice_id: str,
    request: ClientPortalInvoicePayment,
    principal: Annotated[Principal, Depends(_client_principal)],
    database: Annotated[TenantSession, Depends(get_db)],
) -> ClientPortalInvoiceResponse:
    _require_online_card_payments()
    invoice = database.get(Invoice, invoice_id)
    if invoice is None or invoice.client_id != principal.client_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invoice not found")
    try:
        return _pay_with_card(database, principal, invoice, request.idempotency_key, request.card)
    except BillingError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
