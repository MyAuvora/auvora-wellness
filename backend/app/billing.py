"""Tenant-safe invoice, payment, fulfillment, and refund workflows."""

from __future__ import annotations

import json
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, select

from .audit import record_audit_event, record_system_audit_event
from .communications import queue_client_account_alert, queue_communication
from .config import get_settings
from .database import TenantSession
from .dependencies import Principal
from .models import (
    BillingInterval,
    Client,
    ClientFormSubmission,
    ClientMembership,
    ClientMembershipStatus,
    ClientPackage,
    CommunicationChannel,
    CommunicationKind,
    CreditEntryType,
    CreditLedgerEntry,
    FinancialEvent,
    FinancialEventSubject,
    FormKind,
    FormTemplate,
    Invoice,
    InvoiceItemType,
    InvoiceLine,
    InvoiceStatus,
    Location,
    MembershipPlan,
    Organization,
    PackageOffer,
    Payment,
    PaymentProvider,
    PaymentStatus,
    ProductOffer,
    Refund,
    RefundStatus,
    generate_id,
)
from .payments import (
    PaymentConfigurationError,
    PaymentProviderError,
    StripeGateway,
    StripePaymentIntent,
    StripeRefundResult,
)
from .schemas import (
    DemoCardDetails,
    FinancialEventResponse,
    InvoiceCreate,
    InvoiceLineResponse,
    InvoiceResponse,
    PaymentCreate,
    PaymentResponse,
    RefundCreate,
    RefundResponse,
    SaleCreate,
)


@dataclass(frozen=True)
class BillingError(Exception):
    status_code: int
    detail: str


@dataclass(frozen=True)
class PaymentResult:
    invoice: InvoiceResponse
    client_secret: str | None = None


DEMO_CARD_PAYMENT_PREFIX = "demo_card_"
DEMO_CARD_DECLINED_NUMBERS = frozenset({"4000000000000002", "4000000000009995"})


def card_payments_demo_mode() -> bool:
    return get_settings().card_payments_mode == "demo"


def is_demo_card_payment(payment: Payment) -> bool:
    return payment.provider is PaymentProvider.STRIPE and (
        payment.provider_payment_id or ""
    ).startswith(DEMO_CARD_PAYMENT_PREFIX)


def _passes_luhn(digits: str) -> bool:
    total = 0
    for index, character in enumerate(reversed(digits)):
        value = int(character)
        if index % 2:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def validate_demo_card(card: DemoCardDetails | None) -> str:
    if card is None:
        raise BillingError(422, "Enter the card details")
    digits = re.sub(r"[\s-]", "", card.number)
    if not digits.isdigit() or not 12 <= len(digits) <= 19 or not _passes_luhn(digits):
        raise BillingError(422, "The card number is not valid")
    today = date.today()
    if (card.exp_year, card.exp_month) < (today.year, today.month):
        raise BillingError(422, "The card has expired")
    if digits in DEMO_CARD_DECLINED_NUMBERS:
        raise BillingError(402, "The card was declined (demo)")
    return digits[-4:]


def _organization_stripe_account(database: TenantSession, organization_id: str) -> str | None:
    organization = database.get(Organization, organization_id)
    return organization.stripe_account_id if organization is not None else None


def _connected_stripe_account(
    database: TenantSession, organization_id: str, gateway: StripeGateway
) -> str:
    if not gateway.configured:
        raise PaymentConfigurationError("Stripe is not configured")
    organization = database.get(Organization, organization_id)
    if (
        organization is None
        or not organization.stripe_account_id
        or not organization.stripe_charges_enabled
    ):
        raise BillingError(409, "Connect a Stripe account in Settings before taking card payments")
    return organization.stripe_account_id


def _validate_stripe_payment_intent(
    intent: StripePaymentIntent, payment: Payment, invoice: Invoice
) -> None:
    if intent.amount_cents != payment.amount_cents or intent.currency.lower() != invoice.currency:
        raise PaymentProviderError("Stripe PaymentIntent total or currency does not match invoice")
    if intent.status == "succeeded" and intent.amount_received_cents != payment.amount_cents:
        raise PaymentProviderError("Stripe PaymentIntent received amount does not match payment")


def _validate_stripe_refund(result: StripeRefundResult, refund: Refund, invoice: Invoice) -> None:
    if result.amount_cents != refund.amount_cents or result.currency.lower() != invoice.currency:
        raise PaymentProviderError("Stripe refund total or currency does not match invoice")


def get_invoice_response(
    database: TenantSession, invoice: Invoice, *, client_secret: str | None = None
) -> InvoiceResponse:
    lines = database.execute(
        select(InvoiceLine).where(InvoiceLine.invoice_id == invoice.id).order_by(InvoiceLine.id)
    ).scalars()
    payments = database.execute(
        select(Payment).where(Payment.invoice_id == invoice.id).order_by(Payment.created_at)
    ).scalars()
    refunds = database.execute(
        select(Refund).where(Refund.invoice_id == invoice.id).order_by(Refund.created_at)
    ).scalars()
    events = database.execute(
        select(FinancialEvent)
        .where(FinancialEvent.invoice_id == invoice.id)
        .order_by(FinancialEvent.created_at)
    ).scalars()
    payment_responses = [PaymentResponse.model_validate(payment) for payment in payments]
    if client_secret and payment_responses:
        payment_responses[-1] = payment_responses[-1].model_copy(
            update={"client_secret": client_secret}
        )
    return InvoiceResponse(
        id=invoice.id,
        number=invoice.number,
        client_id=invoice.client_id,
        location_id=invoice.location_id,
        status=invoice.status,
        currency=invoice.currency,
        subtotal_cents=invoice.subtotal_cents,
        discount_cents=invoice.discount_cents,
        tax_cents=invoice.tax_cents,
        total_cents=invoice.total_cents,
        amount_paid_cents=invoice.amount_paid_cents,
        amount_refunded_cents=invoice.amount_refunded_cents,
        note=invoice.note,
        created_at=invoice.created_at,
        updated_at=invoice.updated_at,
        lines=[InvoiceLineResponse.model_validate(line) for line in lines],
        payments=payment_responses,
        refunds=[RefundResponse.model_validate(refund) for refund in refunds],
        events=[FinancialEventResponse.model_validate(event) for event in events],
    )


def create_invoice(
    database: TenantSession,
    principal: Principal,
    client: Client,
    request: InvoiceCreate,
) -> InvoiceResponse:
    idempotency_key = f"invoice:{request.idempotency_key.strip()}"
    client = database.execute(
        select(Client).where(Client.id == client.id).with_for_update()
    ).scalar_one()
    existing = database.execute(
        select(Invoice).where(Invoice.idempotency_key == idempotency_key)
    ).scalar_one_or_none()
    if existing is not None:
        existing_line = database.execute(
            select(InvoiceLine).where(InvoiceLine.invoice_id == existing.id)
        ).scalar_one()
        existing_item_id = (
            existing_line.membership_plan_id
            if existing_line.item_type is InvoiceItemType.MEMBERSHIP
            else existing_line.package_offer_id
        )
        if (
            existing.client_id != client.id
            or existing.location_id != request.location_id
            or existing_line.item_type is not request.item_type
            or existing_item_id != request.item_id
            or existing.tax_cents != request.tax_cents
            or existing.note != request.note.strip()
        ):
            raise BillingError(409, "Invoice idempotency key was used for another request")
        return get_invoice_response(database, existing)

    if request.item_type is InvoiceItemType.PRODUCT:
        raise BillingError(422, "Sell products through a sale")
    require_purchase_agreement(database, client.id, request.location_id, {request.item_type})
    if request.item_type is InvoiceItemType.MEMBERSHIP:
        plan = database.get(MembershipPlan, request.item_id)
        if plan is None:
            raise BillingError(404, "Membership plan not found")
        if not plan.active:
            raise BillingError(409, "Membership plan is inactive")
        description = plan.name
        amount_cents = plan.price_cents
        membership_plan_id = plan.id
        package_offer_id = None
        modality_id = plan.modality_id
        included_credits = plan.included_credits
        billing_interval = plan.billing_interval.value
        valid_for_days = None
    else:
        offer = database.get(PackageOffer, request.item_id)
        if offer is None:
            raise BillingError(404, "Package offer not found")
        if not offer.active:
            raise BillingError(409, "Package offer is inactive")
        description = offer.name
        amount_cents = offer.price_cents
        membership_plan_id = None
        package_offer_id = offer.id
        modality_id = offer.modality_id
        included_credits = offer.included_credits
        billing_interval = None
        valid_for_days = offer.valid_for_days

    invoice_id = _id_from_key(principal.organization_id, "invoice", idempotency_key)
    invoice = Invoice(
        id=invoice_id,
        organization_id=principal.organization_id,
        number=f"INV-{invoice_id.rsplit('_', 1)[1][:8].upper()}",
        client_id=client.id,
        location_id=request.location_id,
        status=InvoiceStatus.OPEN,
        currency="usd",
        subtotal_cents=amount_cents,
        tax_cents=request.tax_cents,
        total_cents=amount_cents + request.tax_cents,
        amount_paid_cents=0,
        amount_refunded_cents=0,
        idempotency_key=idempotency_key,
        note=request.note.strip(),
        created_by_user_id=principal.user_id,
    )
    line = InvoiceLine(
        id=generate_id("invoice_line"),
        organization_id=principal.organization_id,
        invoice_id=invoice.id,
        item_type=request.item_type,
        membership_plan_id=membership_plan_id,
        package_offer_id=package_offer_id,
        description=description,
        modality_id=modality_id,
        included_credits=included_credits,
        billing_interval=billing_interval,
        valid_for_days=valid_for_days,
        quantity=1,
        unit_amount_cents=amount_cents,
        line_total_cents=amount_cents,
    )
    database.add_all([invoice, line])
    database.flush()
    _add_event(
        database,
        organization_id=principal.organization_id,
        invoice_id=invoice.id,
        subject=FinancialEventSubject.INVOICE,
        event_type="invoice.created",
        idempotency_key=f"{idempotency_key}:created",
        detail={"number": invoice.number, "total_cents": invoice.total_cents},
        actor_user_id=principal.user_id,
    )
    record_audit_event(
        database,
        principal,
        action="invoice.create",
        entity_type="invoice",
        entity_id=invoice.id,
        detail={
            "client_id": client.id,
            "item_type": request.item_type.value,
            "item_id": request.item_id,
            "total_cents": invoice.total_cents,
        },
    )
    database.flush()
    return get_invoice_response(database, invoice)


CURRENT_MEMBERSHIP_STATUSES = frozenset(
    {
        ClientMembershipStatus.PENDING,
        ClientMembershipStatus.ACTIVE,
        ClientMembershipStatus.PAUSED,
        ClientMembershipStatus.PAST_DUE,
    }
)


def purchase_agreement(database: TenantSession, location_id: str) -> FormTemplate | None:
    return database.execute(
        select(FormTemplate)
        .where(
            FormTemplate.kind == FormKind.PURCHASE_AGREEMENT,
            FormTemplate.active.is_(True),
            (FormTemplate.location_id == location_id) | FormTemplate.location_id.is_(None),
        )
        .order_by(FormTemplate.location_id.is_(None), FormTemplate.version.desc())
        .limit(1)
    ).scalar_one_or_none()


def require_purchase_agreement(
    database: TenantSession,
    client_id: str,
    location_id: str,
    item_types: set[InvoiceItemType],
) -> None:
    """Memberships and packages need the current purchase agreement signed first."""
    if not item_types & {InvoiceItemType.MEMBERSHIP, InvoiceItemType.PACKAGE}:
        return
    template = purchase_agreement(database, location_id)
    if template is None:
        return
    now = datetime.now(timezone.utc)
    signed = database.execute(
        select(ClientFormSubmission.id)
        .where(
            ClientFormSubmission.client_id == client_id,
            ClientFormSubmission.template_id == template.id,
            ClientFormSubmission.template_version == template.version,
            ClientFormSubmission.signed_at.is_not(None),
            ClientFormSubmission.expires_at.is_(None) | (ClientFormSubmission.expires_at > now),
        )
        .limit(1)
    ).scalar_one_or_none()
    if signed is None:
        raise BillingError(
            409, f'The client must sign "{template.name}" before buying a membership or package'
        )


def sales_tax_cents(taxable_cents: int, rate_bps: int) -> int:
    return (taxable_cents * rate_bps + 5000) // 10000


def create_sale(
    database: TenantSession,
    principal: Principal,
    client: Client,
    request: SaleCreate,
) -> InvoiceResponse:
    """Create one invoice for a cart of memberships, packages and products."""
    idempotency_key = f"sale:{request.idempotency_key.strip()}"
    client = database.execute(
        select(Client).where(Client.id == client.id).with_for_update()
    ).scalar_one()
    existing = database.execute(
        select(Invoice).where(Invoice.idempotency_key == idempotency_key)
    ).scalar_one_or_none()
    if existing is not None:
        if existing.client_id != client.id or existing.location_id != request.location_id:
            raise BillingError(409, "Sale idempotency key was used for another request")
        existing_lines = database.execute(
            select(InvoiceLine).where(InvoiceLine.invoice_id == existing.id)
        ).scalars()
        existing_items = sorted(
            (
                line.item_type.value,
                line.membership_plan_id or line.package_offer_id or line.product_offer_id or "",
                line.quantity,
            )
            for line in existing_lines
        )
        requested_items = sorted(
            (item.item_type.value, item.item_id, item.quantity) for item in request.items
        )
        if existing_items != requested_items or existing.discount_cents != request.discount_cents:
            raise BillingError(
                409, "This checkout was started with different items. Start a new checkout."
            )
        return get_invoice_response(database, existing)
    location = database.get(Location, request.location_id)
    if location is None:
        raise BillingError(404, "Location not found")
    offers = [
        (item.item_type, item.item_id)
        for item in request.items
        if item.item_type is not InvoiceItemType.PRODUCT
    ]
    if len(offers) != len(set(offers)):
        raise BillingError(422, "Each membership or package can be added only once per sale")
    plan_ids = {
        item.item_id for item in request.items if item.item_type is InvoiceItemType.MEMBERSHIP
    }
    if (
        plan_ids
        and database.execute(
            select(ClientMembership.id)
            .where(
                ClientMembership.client_id == client.id,
                ClientMembership.plan_id.in_(plan_ids),
                ClientMembership.status.in_(CURRENT_MEMBERSHIP_STATUSES),
            )
            .limit(1)
        ).scalar_one_or_none()
    ):
        raise BillingError(409, "Client already has a current enrollment in this plan")
    require_purchase_agreement(
        database, client.id, location.id, {item.item_type for item in request.items}
    )

    invoice_id = _id_from_key(principal.organization_id, "invoice", idempotency_key)
    lines: list[InvoiceLine] = []
    taxable_cents = 0
    for item in request.items:
        common = {
            "id": generate_id("invoice_line"),
            "organization_id": principal.organization_id,
            "invoice_id": invoice_id,
            "item_type": item.item_type,
            "quantity": item.quantity,
        }
        if item.item_type is InvoiceItemType.PRODUCT:
            product = database.get(ProductOffer, item.item_id)
            if product is None:
                raise BillingError(404, "Product not found")
            if not product.active:
                raise BillingError(409, f"{product.name} is no longer sold")
            line = InvoiceLine(
                **common,
                product_offer_id=product.id,
                description=product.name,
                included_credits=0,
                unit_amount_cents=product.price_cents,
                line_total_cents=product.price_cents * item.quantity,
            )
            if product.taxable:
                taxable_cents += line.line_total_cents
        else:
            if item.quantity != 1:
                raise BillingError(400, "Memberships and packages are sold one at a time")
            if item.item_type is InvoiceItemType.MEMBERSHIP:
                plan = database.get(MembershipPlan, item.item_id)
                if plan is None:
                    raise BillingError(404, "Membership plan not found")
                if not plan.active:
                    raise BillingError(409, "Membership plan is inactive")
                line = InvoiceLine(
                    **common,
                    membership_plan_id=plan.id,
                    description=plan.name,
                    modality_id=plan.modality_id,
                    included_credits=plan.included_credits,
                    billing_interval=plan.billing_interval.value,
                    unit_amount_cents=plan.price_cents,
                    line_total_cents=plan.price_cents,
                )
            else:
                offer = database.get(PackageOffer, item.item_id)
                if offer is None:
                    raise BillingError(404, "Package offer not found")
                if not offer.active:
                    raise BillingError(409, "Package offer is inactive")
                line = InvoiceLine(
                    **common,
                    package_offer_id=offer.id,
                    description=offer.name,
                    modality_id=offer.modality_id,
                    included_credits=offer.included_credits,
                    valid_for_days=offer.valid_for_days,
                    unit_amount_cents=offer.price_cents,
                    line_total_cents=offer.price_cents,
                )
        lines.append(line)

    subtotal_cents = sum(line.line_total_cents for line in lines)
    discount_cents = request.discount_cents
    if discount_cents > subtotal_cents:
        raise BillingError(400, "The discount is larger than the sale")
    discount_reason = request.discount_reason.strip()
    if discount_cents and not discount_reason:
        raise BillingError(400, "Give a reason for the discount")
    if subtotal_cents - discount_cents <= 0:
        raise BillingError(400, "A sale must have something to pay")
    taxable_after_discount = taxable_cents - (
        discount_cents * taxable_cents // subtotal_cents if subtotal_cents else 0
    )
    tax_cents = sales_tax_cents(taxable_after_discount, location.sales_tax_rate_bps)
    note = request.note.strip()
    if discount_cents:
        note = f"{note}\nDiscount: {discount_reason}".strip()
    invoice = Invoice(
        id=invoice_id,
        organization_id=principal.organization_id,
        number=f"INV-{invoice_id.rsplit('_', 1)[1][:8].upper()}",
        client_id=client.id,
        location_id=request.location_id,
        status=InvoiceStatus.OPEN,
        currency="usd",
        subtotal_cents=subtotal_cents,
        discount_cents=discount_cents,
        tax_cents=tax_cents,
        total_cents=subtotal_cents - discount_cents + tax_cents,
        amount_paid_cents=0,
        amount_refunded_cents=0,
        idempotency_key=idempotency_key,
        note=note,
        created_by_user_id=principal.user_id,
    )
    database.add(invoice)
    database.flush()
    database.add_all(lines)
    database.flush()
    _add_event(
        database,
        organization_id=principal.organization_id,
        invoice_id=invoice.id,
        subject=FinancialEventSubject.INVOICE,
        event_type="invoice.created",
        idempotency_key=f"{idempotency_key}:created",
        detail={"number": invoice.number, "total_cents": invoice.total_cents},
        actor_user_id=principal.user_id,
    )
    record_audit_event(
        database,
        principal,
        action="invoice.create",
        entity_type="invoice",
        entity_id=invoice.id,
        detail={
            "client_id": client.id,
            "items": [
                {"item_type": item.item_type.value, "item_id": item.item_id, "qty": item.quantity}
                for item in request.items
            ],
            "discount_cents": discount_cents,
            "discount_reason": discount_reason,
            "tax_cents": tax_cents,
            "total_cents": invoice.total_cents,
        },
    )
    database.flush()
    return get_invoice_response(database, invoice)


def _money(cents: int) -> str:
    return f"${cents / 100:,.2f}"


def receipt_text(database: TenantSession, invoice: Invoice) -> str:
    lines = database.execute(
        select(InvoiceLine).where(InvoiceLine.invoice_id == invoice.id).order_by(InvoiceLine.id)
    ).scalars()
    payments = database.execute(
        select(Payment).where(
            Payment.invoice_id == invoice.id, Payment.status == PaymentStatus.SUCCEEDED
        )
    ).scalars()
    rows = [f"Receipt {invoice.number} · {invoice.created_at:%B %d, %Y}", ""]
    for line in lines:
        quantity = f"{line.quantity} × " if line.quantity > 1 else ""
        rows.append(f"{quantity}{line.description}: {_money(line.line_total_cents)}")
    rows += ["", f"Subtotal: {_money(invoice.subtotal_cents)}"]
    if invoice.discount_cents:
        rows.append(f"Discount: -{_money(invoice.discount_cents)}")
    if invoice.tax_cents:
        rows.append(f"Sales tax: {_money(invoice.tax_cents)}")
    rows.append(f"Total: {_money(invoice.total_cents)}")
    for payment in payments:
        rows.append(f"Paid by {payment.provider.value}: {_money(payment.amount_cents)}")
    if invoice.amount_refunded_cents:
        rows.append(f"Refunded: {_money(invoice.amount_refunded_cents)}")
    return "\n".join(rows)


def queue_receipt(database: TenantSession, principal: Principal, invoice: Invoice) -> QueueReceipt:
    if invoice.amount_paid_cents <= 0:
        raise BillingError(409, "A receipt can only be sent after payment")
    organization = database.get(Organization, invoice.organization_id)
    studio = organization.name if organization is not None else "Auvora Wellness"
    queued = queue_communication(
        database,
        organization_id=invoice.organization_id,
        client_id=invoice.client_id,
        location_id=invoice.location_id,
        channel=CommunicationChannel.EMAIL,
        kind=CommunicationKind.RECEIPT,
        subject=f"Your {studio} receipt {invoice.number}",
        body="Hi {{client_first_name}}, thanks for your purchase.\n\n"
        + receipt_text(database, invoice).replace("{{", "{ {"),
        marketing=False,
        created_by_user_id=principal.user_id,
    )
    record_audit_event(
        database,
        principal,
        action="invoice.receipt",
        entity_type="invoice",
        entity_id=invoice.id,
        detail={"message_id": queued.message.id, "suppressed": queued.suppressed},
    )
    database.flush()
    return QueueReceipt(
        status=queued.message.status.value,
        recipient=queued.message.recipient,
        reason=queued.message.last_error,
    )


@dataclass(frozen=True)
class QueueReceipt:
    status: str
    recipient: str | None
    reason: str | None


def create_payment(
    database: TenantSession,
    principal: Principal,
    invoice: Invoice,
    request: PaymentCreate,
    gateway: StripeGateway,
) -> PaymentResult:
    idempotency_key = f"payment:{request.idempotency_key.strip()}"
    invoice = database.execute(
        select(Invoice).where(Invoice.id == invoice.id).with_for_update()
    ).scalar_one()
    existing = database.execute(
        select(Payment).where(Payment.idempotency_key == idempotency_key)
    ).scalar_one_or_none()
    if existing is not None:
        external_reference_mismatch = (
            request.provider is PaymentProvider.EXTERNAL
            and existing.provider_payment_id != request.external_reference
        )
        if (
            existing.invoice_id != invoice.id
            or existing.provider is not request.provider
            or external_reference_mismatch
        ):
            raise BillingError(409, "Payment idempotency key was used for another request")
        client_secret = None
        if (
            existing.provider is PaymentProvider.STRIPE
            and existing.provider_payment_id
            and not is_demo_card_payment(existing)
        ):
            intent = gateway.retrieve_payment_intent(
                existing.provider_payment_id,
                stripe_account=_organization_stripe_account(database, principal.organization_id),
            )
            _validate_stripe_payment_intent(intent, existing, invoice)
            client_secret = intent.client_secret
        return PaymentResult(get_invoice_response(database, invoice, client_secret=client_secret))

    if invoice.status in {
        InvoiceStatus.PAID,
        InvoiceStatus.VOID,
        InvoiceStatus.PARTIALLY_REFUNDED,
        InvoiceStatus.REFUNDED,
    }:
        raise BillingError(409, f"Invoice cannot be paid while {invoice.status.value}")
    amount_cents = invoice.total_cents - invoice.amount_paid_cents
    if amount_cents <= 0:
        raise BillingError(409, "Invoice has no remaining balance")
    if request.provider is PaymentProvider.EXTERNAL and not request.external_reference:
        raise BillingError(422, "External payments require an external reference")
    demo_card = request.provider is PaymentProvider.STRIPE and card_payments_demo_mode()
    card_last4 = validate_demo_card(request.demo_card) if demo_card else None
    stripe_account = (
        _connected_stripe_account(database, principal.organization_id, gateway)
        if request.provider is PaymentProvider.STRIPE and not demo_card
        else None
    )
    pending_payment = database.execute(
        select(Payment.id).where(
            Payment.invoice_id == invoice.id,
            Payment.status == PaymentStatus.PENDING,
        )
    ).scalar_one_or_none()
    if pending_payment is not None:
        raise BillingError(409, "Invoice already has a pending payment")

    payment = Payment(
        id=_id_from_key(principal.organization_id, "payment", idempotency_key),
        organization_id=principal.organization_id,
        invoice_id=invoice.id,
        provider=request.provider,
        status=PaymentStatus.PENDING,
        amount_cents=amount_cents,
        provider_payment_id=request.external_reference,
        idempotency_key=idempotency_key,
        failure_message="",
        actor_user_id=principal.user_id,
    )
    database.add(payment)
    database.flush()
    _add_event(
        database,
        organization_id=principal.organization_id,
        invoice_id=invoice.id,
        payment_id=payment.id,
        subject=FinancialEventSubject.PAYMENT,
        event_type="payment.created",
        idempotency_key=f"{idempotency_key}:created",
        detail={"provider": payment.provider.value, "amount_cents": amount_cents},
        actor_user_id=principal.user_id,
    )
    database.flush()

    client_secret = None
    if demo_card:
        payment.provider_payment_id = f"{DEMO_CARD_PAYMENT_PREFIX}{payment.id}"
        mark_payment_succeeded(database, payment, provider_event_id=None, principal=principal)
    elif payment.provider is PaymentProvider.STRIPE:
        client = database.execute(
            select(Client).where(Client.id == invoice.client_id).with_for_update()
        ).scalar_one_or_none()
        if client is None:
            raise BillingError(404, "Client not found")
        if not client.stripe_customer_id:
            client.stripe_customer_id = gateway.create_customer(
                name=client.full_name,
                email=client.email,
                organization_id=principal.organization_id,
                client_id=client.id,
                idempotency_key=f"{idempotency_key}:customer",
                stripe_account=stripe_account,
            )
        intent = gateway.create_payment_intent(
            customer_id=client.stripe_customer_id,
            amount_cents=amount_cents,
            currency=invoice.currency,
            organization_id=principal.organization_id,
            invoice_id=invoice.id,
            payment_id=payment.id,
            idempotency_key=idempotency_key,
            stripe_account=stripe_account,
        )
        _validate_stripe_payment_intent(intent, payment, invoice)
        payment.provider_payment_id = intent.id
        client_secret = intent.client_secret
        if intent.status == "succeeded":
            mark_payment_succeeded(database, payment, provider_event_id=None, principal=principal)
        elif intent.status == "canceled":
            mark_payment_canceled(database, payment, provider_event_id=None, principal=principal)
    else:
        if payment.provider is PaymentProvider.CASH:
            payment.provider_payment_id = f"cash_{payment.id}"
        mark_payment_succeeded(database, payment, provider_event_id=None, principal=principal)

    record_audit_event(
        database,
        principal,
        action="payment.create",
        entity_type="payment",
        entity_id=payment.id,
        detail={
            "invoice_id": invoice.id,
            "provider": payment.provider.value,
            "amount_cents": payment.amount_cents,
            **({"demo_card_last4": card_last4} if card_last4 else {}),
        },
    )
    database.flush()
    return PaymentResult(
        get_invoice_response(database, invoice, client_secret=client_secret), client_secret
    )


def mark_payment_succeeded(
    database: TenantSession,
    payment: Payment,
    *,
    provider_event_id: str | None,
    principal: Principal | None,
) -> None:
    if payment.status is PaymentStatus.SUCCEEDED:
        return
    if payment.status is not PaymentStatus.PENDING:
        raise BillingError(409, f"Payment cannot succeed while {payment.status.value}")
    invoice = database.execute(
        select(Invoice).where(Invoice.id == payment.invoice_id).with_for_update()
    ).scalar_one()
    payment.status = PaymentStatus.SUCCEEDED
    payment.failure_message = ""
    payment.processed_at = datetime.now(timezone.utc)
    invoice.amount_paid_cents += payment.amount_cents
    invoice.status = InvoiceStatus.PAID
    _fulfill_invoice(database, invoice, payment.actor_user_id)
    _add_event(
        database,
        organization_id=invoice.organization_id,
        invoice_id=invoice.id,
        payment_id=payment.id,
        subject=FinancialEventSubject.PAYMENT,
        event_type="payment.succeeded",
        idempotency_key=f"payment:{payment.id}:succeeded",
        provider_event_id=provider_event_id,
        detail={"amount_cents": payment.amount_cents},
        actor_user_id=payment.actor_user_id,
    )
    _add_event(
        database,
        organization_id=invoice.organization_id,
        invoice_id=invoice.id,
        subject=FinancialEventSubject.INVOICE,
        event_type="invoice.paid",
        idempotency_key=f"invoice:{invoice.id}:paid",
        detail={"payment_id": payment.id},
        actor_user_id=payment.actor_user_id,
    )
    _record_payment_audit(database, principal, payment, "payment.succeed")


def mark_payment_canceled(
    database: TenantSession,
    payment: Payment,
    *,
    provider_event_id: str | None,
    principal: Principal | None,
) -> None:
    if payment.status is PaymentStatus.CANCELED:
        return
    if payment.status is not PaymentStatus.PENDING:
        raise BillingError(409, f"Payment cannot be canceled while {payment.status.value}")
    invoice = database.execute(
        select(Invoice).where(Invoice.id == payment.invoice_id).with_for_update()
    ).scalar_one()
    payment.status = PaymentStatus.CANCELED
    payment.failure_message = "Stripe payment was canceled"
    payment.processed_at = datetime.now(timezone.utc)
    invoice.status = InvoiceStatus.PAYMENT_FAILED
    _add_event(
        database,
        organization_id=invoice.organization_id,
        invoice_id=invoice.id,
        payment_id=payment.id,
        subject=FinancialEventSubject.PAYMENT,
        event_type="payment.canceled",
        idempotency_key=f"payment:{payment.id}:canceled",
        provider_event_id=provider_event_id,
        detail={},
        actor_user_id=payment.actor_user_id,
    )
    _record_payment_audit(database, principal, payment, "payment.cancel")


def mark_payment_failed(
    database: TenantSession,
    payment: Payment,
    *,
    failure_message: str,
    provider_event_id: str | None,
    principal: Principal | None,
) -> None:
    if payment.status is PaymentStatus.FAILED:
        return
    if payment.status is not PaymentStatus.PENDING:
        raise BillingError(409, f"Payment cannot fail while {payment.status.value}")
    invoice = database.execute(
        select(Invoice).where(Invoice.id == payment.invoice_id).with_for_update()
    ).scalar_one()
    payment.status = PaymentStatus.FAILED
    payment.failure_message = failure_message
    payment.processed_at = datetime.now(timezone.utc)
    invoice.status = InvoiceStatus.PAYMENT_FAILED
    _add_event(
        database,
        organization_id=invoice.organization_id,
        invoice_id=invoice.id,
        payment_id=payment.id,
        subject=FinancialEventSubject.PAYMENT,
        event_type="payment.failed",
        idempotency_key=f"payment:{payment.id}:failed",
        provider_event_id=provider_event_id,
        detail={"failure_message": failure_message},
        actor_user_id=payment.actor_user_id,
    )
    _record_payment_audit(database, principal, payment, "payment.fail")


def create_refund(
    database: TenantSession,
    principal: Principal,
    payment: Payment,
    request: RefundCreate,
    gateway: StripeGateway,
) -> InvoiceResponse:
    idempotency_key = f"refund:{request.idempotency_key.strip()}"
    invoice = database.execute(
        select(Invoice).where(Invoice.id == payment.invoice_id).with_for_update()
    ).scalar_one()
    existing = database.execute(
        select(Refund).where(Refund.idempotency_key == idempotency_key)
    ).scalar_one_or_none()
    if existing is not None:
        if (
            existing.payment_id != payment.id
            or existing.amount_cents != request.amount_cents
            or existing.reason != request.reason.strip()
        ):
            raise BillingError(409, "Refund idempotency key was used for another request")
        return get_invoice_response(database, invoice)
    if payment.status is not PaymentStatus.SUCCEEDED:
        raise BillingError(409, "Only successful payments can be refunded")
    committed_refunds = int(
        database.execute(
            select(func.coalesce(func.sum(Refund.amount_cents), 0)).where(
                Refund.payment_id == payment.id,
                Refund.status.in_({RefundStatus.PENDING, RefundStatus.SUCCEEDED}),
            )
        ).scalar_one()
    )
    refundable = payment.amount_cents - committed_refunds
    if request.amount_cents > refundable:
        raise BillingError(409, "Refund exceeds the payment's refundable amount")
    if request.amount_cents != refundable:
        raise BillingError(409, "Fulfilled membership and package sales require a full refund")
    _validate_fulfillment_reversal(database, invoice)

    refund = Refund(
        id=_id_from_key(principal.organization_id, "refund", idempotency_key),
        organization_id=principal.organization_id,
        invoice_id=invoice.id,
        payment_id=payment.id,
        status=RefundStatus.PENDING,
        amount_cents=request.amount_cents,
        provider_refund_id=None,
        idempotency_key=idempotency_key,
        reason=request.reason.strip(),
        failure_message="",
        actor_user_id=principal.user_id,
    )
    database.add(refund)
    database.flush()
    _add_event(
        database,
        organization_id=principal.organization_id,
        invoice_id=invoice.id,
        refund_id=refund.id,
        subject=FinancialEventSubject.REFUND,
        event_type="refund.created",
        idempotency_key=f"{idempotency_key}:created",
        detail={"amount_cents": refund.amount_cents, "reason": refund.reason},
        actor_user_id=principal.user_id,
    )
    database.flush()

    if payment.provider is PaymentProvider.STRIPE and not is_demo_card_payment(payment):
        if not payment.provider_payment_id:
            raise BillingError(409, "Stripe payment reference is missing")
        result = gateway.create_refund(
            provider_payment_id=payment.provider_payment_id,
            amount_cents=refund.amount_cents,
            organization_id=principal.organization_id,
            invoice_id=invoice.id,
            refund_id=refund.id,
            idempotency_key=idempotency_key,
            stripe_account=_organization_stripe_account(database, principal.organization_id),
        )
        _validate_stripe_refund(result, refund, invoice)
        refund.provider_refund_id = result.id
        if result.status == "succeeded":
            mark_refund_succeeded(database, refund, provider_event_id=None, principal=principal)
        elif result.status in {"failed", "canceled"}:
            mark_refund_failed(
                database,
                refund,
                failure_message="Stripe refund failed",
                provider_event_id=None,
                principal=principal,
            )
    else:
        refund.provider_refund_id = (
            f"demo_refund_{refund.id}" if is_demo_card_payment(payment) else f"manual_{refund.id}"
        )
        mark_refund_succeeded(database, refund, provider_event_id=None, principal=principal)

    record_audit_event(
        database,
        principal,
        action="refund.create",
        entity_type="refund",
        entity_id=refund.id,
        detail={
            "payment_id": payment.id,
            "amount_cents": refund.amount_cents,
            "reason": refund.reason,
        },
    )
    database.flush()
    return get_invoice_response(database, invoice)


def mark_refund_succeeded(
    database: TenantSession,
    refund: Refund,
    *,
    provider_event_id: str | None,
    principal: Principal | None,
) -> None:
    if refund.status is RefundStatus.SUCCEEDED:
        return
    if refund.status is not RefundStatus.PENDING:
        raise BillingError(409, f"Refund cannot succeed while {refund.status.value}")
    invoice = database.execute(
        select(Invoice).where(Invoice.id == refund.invoice_id).with_for_update()
    ).scalar_one()
    _validate_fulfillment_reversal(database, invoice)
    refund.status = RefundStatus.SUCCEEDED
    refund.failure_message = ""
    refund.processed_at = datetime.now(timezone.utc)
    invoice.amount_refunded_cents += refund.amount_cents
    invoice.status = (
        InvoiceStatus.REFUNDED
        if invoice.amount_refunded_cents == invoice.amount_paid_cents
        else InvoiceStatus.PARTIALLY_REFUNDED
    )
    if invoice.status is InvoiceStatus.REFUNDED:
        _reverse_fulfillment(database, invoice, refund)
    _add_event(
        database,
        organization_id=invoice.organization_id,
        invoice_id=invoice.id,
        refund_id=refund.id,
        subject=FinancialEventSubject.REFUND,
        event_type="refund.succeeded",
        idempotency_key=f"refund:{refund.id}:succeeded",
        provider_event_id=provider_event_id,
        detail={"amount_cents": refund.amount_cents},
        actor_user_id=refund.actor_user_id,
    )
    _add_event(
        database,
        organization_id=invoice.organization_id,
        invoice_id=invoice.id,
        subject=FinancialEventSubject.INVOICE,
        event_type=f"invoice.{invoice.status.value}",
        idempotency_key=f"invoice:{invoice.id}:{invoice.status.value}",
        detail={"refund_id": refund.id},
        actor_user_id=refund.actor_user_id,
    )
    _record_refund_audit(database, principal, refund, "refund.succeed")


def mark_refund_failed(
    database: TenantSession,
    refund: Refund,
    *,
    failure_message: str,
    provider_event_id: str | None,
    principal: Principal | None,
) -> None:
    if refund.status is RefundStatus.FAILED:
        return
    if refund.status is not RefundStatus.PENDING:
        raise BillingError(409, f"Refund cannot fail while {refund.status.value}")
    refund.status = RefundStatus.FAILED
    refund.failure_message = failure_message
    refund.processed_at = datetime.now(timezone.utc)
    _add_event(
        database,
        organization_id=refund.organization_id,
        invoice_id=refund.invoice_id,
        refund_id=refund.id,
        subject=FinancialEventSubject.REFUND,
        event_type="refund.failed",
        idempotency_key=f"refund:{refund.id}:failed",
        provider_event_id=provider_event_id,
        detail={"failure_message": failure_message},
        actor_user_id=refund.actor_user_id,
    )
    _record_refund_audit(database, principal, refund, "refund.fail")


def _fulfill_invoice(database: TenantSession, invoice: Invoice, actor_user_id: str | None) -> None:
    lines = database.execute(
        select(InvoiceLine).where(InvoiceLine.invoice_id == invoice.id)
    ).scalars()
    for line in lines:
        reference_key = f"invoice:{invoice.id}:line:{line.id}"
        existing = database.execute(
            select(CreditLedgerEntry.id).where(CreditLedgerEntry.reference_key == reference_key)
        ).scalar_one_or_none()
        if existing is not None:
            continue
        if line.item_type is InvoiceItemType.MEMBERSHIP:
            _fulfill_membership(database, invoice, line, reference_key, actor_user_id)
        elif line.item_type is InvoiceItemType.PACKAGE:
            _fulfill_package(database, invoice, line, reference_key, actor_user_id)


def _fulfill_membership(
    database: TenantSession,
    invoice: Invoice,
    line: InvoiceLine,
    reference_key: str,
    actor_user_id: str | None,
) -> None:
    if not line.membership_plan_id:
        raise BillingError(409, "Invoice membership reference is missing")
    existing = database.execute(
        select(ClientMembership.id).where(
            ClientMembership.client_id == invoice.client_id,
            ClientMembership.plan_id == line.membership_plan_id,
            ClientMembership.status.in_(CURRENT_MEMBERSHIP_STATUSES),
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise BillingError(409, "Client already has a current enrollment in this plan")
    starts_on = date.today()
    membership = ClientMembership(
        id=_id_from_key(invoice.organization_id, "membership", reference_key),
        organization_id=invoice.organization_id,
        client_id=invoice.client_id,
        plan_id=line.membership_plan_id,
        status=ClientMembershipStatus.ACTIVE,
        starts_on=starts_on,
        renews_on=starts_on
        + timedelta(days=365 if line.billing_interval == BillingInterval.ANNUAL.value else 30),
        status_reason=f"Activated by paid invoice {invoice.number}",
    )
    database.add(membership)
    database.flush()
    if line.included_credits > 0:
        database.add(
            CreditLedgerEntry(
                id=generate_id("credit"),
                organization_id=invoice.organization_id,
                client_id=invoice.client_id,
                modality_id=line.modality_id,
                membership_id=membership.id,
                entry_type=CreditEntryType.MEMBERSHIP_GRANT,
                amount=line.included_credits,
                reason=f"Paid {line.description} activation from {invoice.number}",
                reference_key=reference_key,
                actor_user_id=actor_user_id,
            )
        )
    client = database.get(Client, invoice.client_id)
    if client is not None:
        queue_client_account_alert(
            database,
            client=client,
            location_id=invoice.location_id,
            automation_key=f"{reference_key}:communication",
            account_update=(
                f"Payment for {line.description} was received and "
                f"{line.included_credits} visit credits were added."
            ),
            actor="billing",
        )


def _fulfill_package(
    database: TenantSession,
    invoice: Invoice,
    line: InvoiceLine,
    reference_key: str,
    actor_user_id: str | None,
) -> None:
    if not line.package_offer_id:
        raise BillingError(409, "Invoice package reference is missing")
    if line.valid_for_days is None:
        raise BillingError(409, "Invoice package validity snapshot is missing")
    issued_at = datetime.now(timezone.utc)
    client_package = ClientPackage(
        id=generate_id("client_package"),
        organization_id=invoice.organization_id,
        client_id=invoice.client_id,
        package_offer_id=line.package_offer_id,
        credits_granted=line.included_credits,
        issued_at=issued_at,
        expires_at=issued_at + timedelta(days=line.valid_for_days),
        note=f"Purchased on {invoice.number}",
    )
    database.add(client_package)
    database.flush()
    database.add(
        CreditLedgerEntry(
            id=generate_id("credit"),
            organization_id=invoice.organization_id,
            client_id=invoice.client_id,
            modality_id=line.modality_id,
            client_package_id=client_package.id,
            entry_type=CreditEntryType.PACKAGE_GRANT,
            amount=line.included_credits,
            reason=f"Paid {line.description} purchase from {invoice.number}",
            reference_key=reference_key,
            actor_user_id=actor_user_id,
        )
    )
    client = database.get(Client, invoice.client_id)
    if client is not None:
        queue_client_account_alert(
            database,
            client=client,
            location_id=invoice.location_id,
            automation_key=f"{reference_key}:communication",
            account_update=(
                f"Payment for {line.description} was received and "
                f"{line.included_credits} visit credits were added."
            ),
            actor="billing",
        )


def _validate_fulfillment_reversal(database: TenantSession, invoice: Invoice) -> None:
    database.execute(
        select(Client.id).where(Client.id == invoice.client_id).with_for_update()
    ).scalar_one()
    grants = database.execute(
        select(CreditLedgerEntry).where(
            CreditLedgerEntry.client_id == invoice.client_id,
            CreditLedgerEntry.reference_key.like(f"invoice:{invoice.id}:line:%"),
        )
    ).scalars()
    granted: dict[str | None, int] = defaultdict(int)
    for grant in grants:
        granted[grant.modality_id] += grant.amount
    for modality_id, amount in granted.items():
        balance_statement = select(func.coalesce(func.sum(CreditLedgerEntry.amount), 0)).where(
            CreditLedgerEntry.client_id == invoice.client_id
        )
        if modality_id is None:
            balance_statement = balance_statement.where(CreditLedgerEntry.modality_id.is_(None))
        else:
            balance_statement = balance_statement.where(
                CreditLedgerEntry.modality_id == modality_id
            )
        balance = int(database.execute(balance_statement).scalar_one())
        if balance < amount:
            raise BillingError(409, "Refund cannot reverse credits that have already been used")


def _reverse_fulfillment(database: TenantSession, invoice: Invoice, refund: Refund) -> None:
    grants = database.execute(
        select(CreditLedgerEntry).where(
            CreditLedgerEntry.client_id == invoice.client_id,
            CreditLedgerEntry.reference_key.like(f"invoice:{invoice.id}:line:%"),
        )
    ).scalars()
    for grant in grants:
        database.add(
            CreditLedgerEntry(
                id=generate_id("credit"),
                organization_id=invoice.organization_id,
                client_id=invoice.client_id,
                modality_id=grant.modality_id,
                membership_id=grant.membership_id,
                client_package_id=grant.client_package_id,
                entry_type=CreditEntryType.REVERSAL,
                amount=-grant.amount,
                reason=f"Refunded {invoice.number}: {refund.reason}",
                reference_key=f"refund:{refund.id}:grant:{grant.id}",
                actor_user_id=refund.actor_user_id,
            )
        )
    membership_lines = database.execute(
        select(InvoiceLine).where(
            InvoiceLine.invoice_id == invoice.id,
            InvoiceLine.item_type == InvoiceItemType.MEMBERSHIP,
        )
    ).scalars()
    for line in membership_lines:
        reference_key = f"invoice:{invoice.id}:line:{line.id}"
        membership_id = _id_from_key(invoice.organization_id, "membership", reference_key)
        membership = database.get(ClientMembership, membership_id)
        if membership is not None:
            membership.status = ClientMembershipStatus.CANCELED
            membership.status_reason = f"Refunded invoice {invoice.number}"
            membership.ends_on = date.today()


def _id_from_key(organization_id: str, prefix: str, key: str) -> str:
    value = uuid.uuid5(uuid.NAMESPACE_URL, f"{organization_id}:{prefix}:{key}").hex
    return f"{prefix}_{value}"


def _add_event(
    database: TenantSession,
    *,
    organization_id: str,
    invoice_id: str,
    subject: FinancialEventSubject,
    event_type: str,
    idempotency_key: str,
    detail: dict[str, object],
    actor_user_id: str | None,
    payment_id: str | None = None,
    refund_id: str | None = None,
    provider_event_id: str | None = None,
) -> None:
    database.add(
        FinancialEvent(
            id=generate_id("financial_event"),
            organization_id=organization_id,
            invoice_id=invoice_id,
            payment_id=payment_id,
            refund_id=refund_id,
            subject=subject,
            event_type=event_type,
            provider_event_id=provider_event_id,
            idempotency_key=idempotency_key,
            detail=json.dumps(detail, sort_keys=True),
            actor_user_id=actor_user_id,
        )
    )


def _record_payment_audit(
    database: TenantSession, principal: Principal | None, payment: Payment, action: str
) -> None:
    detail = {
        "invoice_id": payment.invoice_id,
        "provider": payment.provider.value,
        "amount_cents": payment.amount_cents,
        "status": payment.status.value,
    }
    if principal is not None:
        record_audit_event(
            database,
            principal,
            action=action,
            entity_type="payment",
            entity_id=payment.id,
            detail=detail,
        )
    else:
        record_system_audit_event(
            database,
            organization_id=payment.organization_id,
            actor="stripe_webhook",
            action=action,
            entity_type="payment",
            entity_id=payment.id,
            detail=detail,
        )


def _record_refund_audit(
    database: TenantSession, principal: Principal | None, refund: Refund, action: str
) -> None:
    detail = {
        "invoice_id": refund.invoice_id,
        "payment_id": refund.payment_id,
        "amount_cents": refund.amount_cents,
        "status": refund.status.value,
    }
    if principal is not None:
        record_audit_event(
            database,
            principal,
            action=action,
            entity_type="refund",
            entity_id=refund.id,
            detail=detail,
        )
    else:
        record_system_audit_event(
            database,
            organization_id=refund.organization_id,
            actor="stripe_webhook",
            action=action,
            entity_type="refund",
            entity_id=refund.id,
            detail=detail,
        )


def sync_stripe_payment(
    database: TenantSession, principal: Principal, payment_id: str, gateway: StripeGateway
) -> InvoiceResponse:
    payment = database.execute(
        select(Payment).where(Payment.id == payment_id).with_for_update()
    ).scalar_one()
    invoice = database.execute(
        select(Invoice).where(Invoice.id == payment.invoice_id).with_for_update()
    ).scalar_one()
    if payment.provider is not PaymentProvider.STRIPE or not payment.provider_payment_id:
        raise BillingError(409, "Only Stripe card payments can be refreshed")
    if is_demo_card_payment(payment):
        return get_invoice_response(database, invoice)
    if payment.status is PaymentStatus.PENDING:
        intent = gateway.retrieve_payment_intent(
            payment.provider_payment_id,
            stripe_account=_organization_stripe_account(database, payment.organization_id),
        )
        _validate_stripe_payment_intent(intent, payment, invoice)
        if intent.status == "succeeded":
            mark_payment_succeeded(database, payment, provider_event_id=None, principal=principal)
        elif intent.status == "canceled":
            mark_payment_canceled(database, payment, provider_event_id=None, principal=principal)
        database.flush()
    return get_invoice_response(database, invoice)
