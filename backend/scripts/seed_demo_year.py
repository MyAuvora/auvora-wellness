"""Fill a demo studio with a realistic, fictional year of activity.

Every generated row id starts with ``dy_`` so the whole year can be removed again:

    python -m scripts.seed_demo_year            # load (skips if already loaded)
    python -m scripts.seed_demo_year --reset    # remove, then load fresh dates
    python -m scripts.seed_demo_year --remove   # remove everything generated
"""

from __future__ import annotations

import argparse
import math
import random
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import String, create_engine, delete, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import (
    TENANT_SETTING,
    SessionLocal,
    TenantSession,
    bind_session_to_organization,
)
from app.models import (
    Appointment,
    AppointmentResource,
    AppointmentStatus,
    BillingInterval,
    Client,
    ClientMembership,
    ClientMembershipStatus,
    ClientPackage,
    CreditEntryType,
    CreditLedgerEntry,
    FormKind,
    FormTemplate,
    Invoice,
    InvoiceItemType,
    InvoiceLine,
    InvoiceStatus,
    Lead,
    Location,
    LocationHours,
    MembershipPlan,
    OrganizationMembership,
    OrganizationRole,
    PackageOffer,
    Payment,
    PaymentProvider,
    PaymentStatus,
    ProductCategory,
    ProductOffer,
    Resource,
    ResourceOperationTask,
    ResourceTaskPriority,
    ResourceTaskStatus,
    ResourceTaskType,
    Service,
    ServiceResource,
    StaffPayRate,
    StaffProfile,
    TenantBase,
    UserAccount,
)

from .seed_demo import ORGANIZATION_ID

PREFIX = "dy_"
CLIENTS = 300
FIRST = (
    "Olivia Liam Emma Noah Ava Elijah Sophia James Isabella Lucas Mia Mason Amelia Ethan "
    "Harper Logan Evelyn Aiden Abigail Jackson Emily Sebastian Ella Mateo Avery Henry Scarlett "
    "Owen Grace Wyatt Chloe Jack Lily Leo Aria Daniel Zoey Caleb Nora Ryan Hannah Nathan"
).split()
LAST = (
    "Smith Johnson Williams Brown Jones Garcia Miller Davis Rodriguez Martinez Hernandez Lopez "
    "Gonzalez Wilson Anderson Thomas Taylor Moore Jackson Martin Lee Perez Thompson White Harris "
    "Sanchez Clark Ramirez Lewis Robinson Walker Young Allen King Wright Scott Torres Nguyen"
).split()
ZIPS = (
    ("32789", "Winter Park", 30),
    ("32792", "Winter Park", 15),
    ("32803", "Orlando", 12),
    ("32751", "Maitland", 10),
    ("32801", "Orlando", 8),
    ("32804", "Orlando", 8),
    ("32814", "Orlando", 7),
    ("32746", "Lake Mary", 5),
    ("32708", "Winter Springs", 5),
)
LEAD_SOURCES = (
    ("website", 30),
    ("social", 25),
    ("referral", 18),
    ("google", 12),
    ("walk_in", 8),
    ("event", 7),
)
SPECIALISTS = (
    ("Sam", "Rivera", "Lead recovery specialist"),
    ("Jordan", "Kim", "Recovery specialist"),
    ("Taylor", "Brooks", "Recovery specialist"),
    ("Morgan", "Diaz", "Part-time specialist"),
)
STAFF_WEIGHTS = (4, 3, 3, 1)
PRODUCTS = (
    ("dy_prod_electrolytes", "Electrolyte water", 400, ProductCategory.RETAIL, True),
    ("dy_prod_shake", "Recovery protein shake", 800, ProductCategory.RETAIL, True),
    ("dy_prod_magnesium", "Magnesium lotion", 2400, ProductCategory.RETAIL, True),
    ("dy_prod_compression", "Compression add-on (15 min)", 2000, ProductCategory.ADD_ON, False),
    ("dy_prod_plunge", "Single cold plunge", 3500, ProductCategory.SESSION, False),
)
PRODUCT_WEIGHTS = (6, 4, 1, 3, 2)
DEMO_SALES_TAX_BPS = 650
AGREEMENT_ID = "dy_form_purchase_agreement"
AGREEMENT_BODY = (
    "Sample terms for the demo studio.\n"
    "1. Memberships renew automatically each month on the purchase date until canceled.\n"
    "2. Cancel or pause with 30 days notice at the front desk or in the client portal.\n"
    "3. Unused membership credits expire at the end of each billing period.\n"
    "4. Packages are non-refundable and expire on the date shown at purchase.\n"
    "5. Late cancellations (under 12 hours) and no-shows use one credit."
)
INTERESTS = ("Float", "Infrared sauna", "Cold plunge", "Red light", "Membership", "Compression")
# Hourly cents, per-session cents, commission basis points.
PAY_RATES = ((2800, 1000, 1000), (2400, 800, 800), (2400, 800, 800), (2000, 500, 500))


# Financial and credit history is append-only by trigger; generated rows are the one exception,
# removed with the triggers paused inside the same transaction.
PROTECTED_TABLES = (
    "invoices",
    "invoice_lines",
    "payments",
    "refunds",
    "financial_events",
    "credit_ledger_entries",
)
# Real sessions can be assigned to a demo specialist; unassign them instead of deleting.
UNLINKED_COLUMNS = frozenset({"staff_user_id"})
INSERT_ORDER = (
    OrganizationMembership,
    StaffProfile,
    StaffPayRate,
    Client,
    Lead,
    ClientMembership,
    ClientPackage,
    Invoice,
    InvoiceLine,
    Payment,
    CreditLedgerEntry,
    Appointment,
    AppointmentResource,
    ResourceOperationTask,
)


@dataclass
class Catalog:
    location: Location
    tz: ZoneInfo
    hours: dict[int, tuple[time, time]]
    services: list[tuple[Service, list[Resource]]]
    plans: list[MembershipPlan]
    packages: list[PackageOffer]
    products: list[ProductOffer]


@dataclass
class Builder:
    db: TenantSession
    rng: random.Random
    now: datetime
    catalog: Catalog
    rows: list[TenantBase] = field(default_factory=list)
    staff: list[str] = field(default_factory=list)
    busy: dict[str, list[tuple[datetime, datetime]]] = field(
        default_factory=lambda: defaultdict(list)
    )
    seq: dict[str, int] = field(default_factory=lambda: defaultdict(int))

    def id(self, kind: str) -> str:
        self.seq[kind] += 1
        return f"{PREFIX}{kind}_{self.seq[kind]:05d}"

    def add(self, row: TenantBase) -> None:
        row.organization_id = ORGANIZATION_ID  # type: ignore[attr-defined]
        self.rows.append(row)

    def local(self, day: date, at: time) -> datetime:
        return datetime.combine(day, at, self.catalog.tz).astimezone(timezone.utc)

    def free(self, resource_id: str, start: datetime, end: datetime) -> bool:
        return all(end <= a or start >= b for a, b in self.busy[resource_id])


def preference_weights(count: int, preferred: tuple[float, ...]) -> list[float]:
    """Favor the first few catalog items; any extra items get weight 1."""
    return [preferred[i] if i < len(preferred) else 1.0 for i in range(count)]


def weighted(rng: random.Random, options: tuple[tuple, ...]) -> tuple:
    return rng.choices(options, weights=[option[-1] for option in options])[0]


def load_catalog(db: TenantSession) -> Catalog:
    locations = list(db.scalars(select(Location).where(Location.active.is_(True))))
    location = next((x for x in locations if x.id == "loc_harbor_winter_park"), locations[0])
    tz = ZoneInfo(location.timezone or "America/New_York")
    hours = {
        h.day_of_week: (h.opens_at, h.closes_at)
        for h in db.scalars(select(LocationHours).where(LocationHours.location_id == location.id))
        if not h.closed and h.opens_at and h.closes_at
    }
    services = []
    for service in db.scalars(
        select(Service).where(Service.location_id == location.id, Service.active.is_(True))
    ):
        resources = list(
            db.scalars(
                select(Resource)
                .join(ServiceResource, ServiceResource.resource_id == Resource.id)
                .where(ServiceResource.service_id == service.id)
            )
        )
        if resources:
            services.append((service, resources))
    plans = [p for p in db.scalars(select(MembershipPlan)) if p.id == "plan_all_access_monthly"]
    for pid, name, price, credits in (
        ("dy_plan_essentials", "Recovery Essentials", 12900, 4),
        ("dy_plan_unlimited", "Unlimited Recovery", 24900, 16),
    ):
        plan = db.get(MembershipPlan, pid) or MembershipPlan(
            id=pid,
            organization_id=ORGANIZATION_ID,
            name=name,
            price_cents=price,
            billing_interval=BillingInterval.MONTHLY,
            included_credits=credits,
            description=f"{credits} recovery credits each month.",
        )
        db.add(plan)
        plans.append(plan)
    packages = [p for p in db.scalars(select(PackageOffer)) if p.id == "package_float_four"]
    for pid, name, price, credits, modality, days in (
        ("dy_pkg_sauna_five", "Sauna Five Pack", 15900, 5, "mod_sauna", 120),
        ("dy_pkg_recovery_ten", "Recovery Ten Pack", 44900, 10, None, 180),
    ):
        offer = db.get(PackageOffer, pid) or PackageOffer(
            id=pid,
            organization_id=ORGANIZATION_ID,
            name=name,
            price_cents=price,
            included_credits=credits,
            modality_id=modality,
            valid_for_days=days,
            description=f"{credits} sessions valid for {days} days.",
        )
        db.add(offer)
        packages.append(offer)
    products = []
    for pid, name, price, category, taxable in PRODUCTS:
        product = db.get(ProductOffer, pid) or ProductOffer(
            id=pid,
            organization_id=ORGANIZATION_ID,
            name=name,
            price_cents=price,
            category=category,
            taxable=taxable,
        )
        db.add(product)
        products.append(product)
    if db.get(FormTemplate, AGREEMENT_ID) is None:
        db.add(
            FormTemplate(
                id=AGREEMENT_ID,
                organization_id=ORGANIZATION_ID,
                name="Membership & package agreement",
                kind=FormKind.PURCHASE_AGREEMENT,
                body=AGREEMENT_BODY,
                requires_signature=True,
            )
        )
    if not location.sales_tax_rate_bps:
        location.sales_tax_rate_bps = DEMO_SALES_TAX_BPS
    db.flush()
    return Catalog(location, tz, hours, services, plans, packages, products)


def invoice(
    b: Builder,
    client: Client,
    at: datetime,
    item: MembershipPlan | PackageOffer,
    failed: bool = False,
) -> None:
    number = b.id("inv")
    price = item.price_cents
    inv = Invoice(
        id=number,
        number=number.replace(PREFIX, "DY-").upper(),
        client_id=client.id,
        location_id=b.catalog.location.id,
        currency="usd",
        subtotal_cents=price,
        tax_cents=0,
        total_cents=price,
        amount_paid_cents=0 if failed else price,
        amount_refunded_cents=0,
        status=InvoiceStatus.PAYMENT_FAILED if failed else InvoiceStatus.PAID,
        idempotency_key=f"{number}:invoice",
        created_by_user_id=_seller(b, number),
        created_at=at,
        updated_at=at,
    )
    is_plan = isinstance(item, MembershipPlan)
    line = InvoiceLine(
        id=b.id("line"),
        invoice_id=inv.id,
        item_type=InvoiceItemType.MEMBERSHIP if is_plan else InvoiceItemType.PACKAGE,
        membership_plan_id=item.id if is_plan else None,
        package_offer_id=None if is_plan else item.id,
        description=item.name,
        modality_id=item.modality_id,
        included_credits=item.included_credits or 0,
        billing_interval=BillingInterval.MONTHLY if is_plan else None,
        valid_for_days=None if is_plan else item.valid_for_days,  # type: ignore[union-attr]
        quantity=1,
        unit_amount_cents=price,
        line_total_cents=price,
    )
    pay = Payment(
        id=b.id("pay"),
        invoice_id=inv.id,
        provider=PaymentProvider.STRIPE,
        status=PaymentStatus.FAILED if failed else PaymentStatus.SUCCEEDED,
        amount_cents=price,
        provider_payment_id=f"demo_card_{number}",
        idempotency_key=f"{number}:payment",
        failure_message="Card declined" if failed else "",
        processed_at=at,
        created_at=at,
    )
    for row in (inv, line, pay):
        b.add(row)


def product_sale(b: Builder, client: Client, at: datetime) -> None:
    product = b.rng.choices(b.catalog.products, weights=PRODUCT_WEIGHTS)[0]
    quantity = b.rng.choices((1, 2, 3), (80, 15, 5))[0] if product.taxable else 1
    subtotal = product.price_cents * quantity
    tax = (
        (subtotal * b.catalog.location.sales_tax_rate_bps + 5000) // 10000 if product.taxable else 0
    )
    number = b.id("inv")
    inv = Invoice(
        id=number,
        number=number.replace(PREFIX, "DY-").upper(),
        client_id=client.id,
        location_id=b.catalog.location.id,
        currency="usd",
        subtotal_cents=subtotal,
        discount_cents=0,
        tax_cents=tax,
        total_cents=subtotal + tax,
        amount_paid_cents=subtotal + tax,
        amount_refunded_cents=0,
        status=InvoiceStatus.PAID,
        idempotency_key=f"{number}:invoice",
        created_by_user_id=_seller(b, number),
        created_at=at,
        updated_at=at,
    )
    line = InvoiceLine(
        id=b.id("line"),
        invoice_id=inv.id,
        item_type=InvoiceItemType.PRODUCT,
        product_offer_id=product.id,
        description=product.name,
        included_credits=0,
        quantity=quantity,
        unit_amount_cents=product.price_cents,
        line_total_cents=subtotal,
    )
    pay = Payment(
        id=b.id("pay"),
        invoice_id=inv.id,
        provider=b.rng.choices((PaymentProvider.STRIPE, PaymentProvider.CASH), (85, 15))[0],
        status=PaymentStatus.SUCCEEDED,
        amount_cents=subtotal + tax,
        provider_payment_id=f"demo_card_{number}",
        idempotency_key=f"{number}:payment",
        failure_message="",
        processed_at=at,
        created_at=at,
    )
    for row in (inv, line, pay):
        b.add(row)


def credit(
    b: Builder,
    client: Client,
    at: datetime,
    kind: CreditEntryType,
    amount: int,
    reason: str,
    **links: str | None,
) -> None:
    entry_id = b.id("credit")
    b.add(
        CreditLedgerEntry(
            id=entry_id,
            client_id=client.id,
            entry_type=kind,
            amount=amount,
            reason=reason,
            reference_key=f"{entry_id}:{kind.value}",
            created_at=at,
            **links,
        )
    )


def pick_start(b: Builder, day: date, duration: int) -> datetime | None:
    opens, closes = b.catalog.hours.get(day.weekday(), (time(7), time(21)))
    first = opens.hour * 60 + opens.minute
    last = closes.hour * 60 + closes.minute - duration
    if last <= first:
        return None
    weekend = day.weekday() >= 5
    slots = list(range(first, last + 1, 15))

    def weight(minute: int) -> float:
        hour = minute / 60
        if weekend:
            return 1 + 3 * math.exp(-((hour - 11) ** 2) / 6)
        return 1 + 3 * math.exp(-((hour - 7) ** 2) / 1.5) + 4 * math.exp(-((hour - 18) ** 2) / 3)

    minute = b.rng.choices(slots, weights=[weight(m) for m in slots])[0]
    return b.local(day, time(minute // 60, minute % 60))


def visit(
    b: Builder, client: Client, day: date, status: AppointmentStatus, modality: str | None = None
) -> Appointment | None:
    options = [s for s in b.catalog.services if modality is None or s[0].modality_id == modality]
    if not options:
        options = b.catalog.services
    service, resources = b.rng.choices(
        options, weights=preference_weights(len(options), (3, 2, 1.4, 1))
    )[0]
    for _ in range(6):
        start = pick_start(b, day, service.duration_minutes)
        if start is None:
            return None
        if status is AppointmentStatus.CONFIRMED and start < b.now:
            status = AppointmentStatus.COMPLETED
        end = start + timedelta(minutes=service.duration_minutes)
        held_from = start - timedelta(minutes=service.setup_buffer_minutes or 0)
        held_to = end + timedelta(minutes=service.turnaround_buffer_minutes or 0)
        releases = status in {AppointmentStatus.CANCELED, AppointmentStatus.LATE_CANCELED}
        resource = next(
            (r for r in resources if releases or b.free(r.id, held_from, held_to)), None
        )
        if resource is None:
            continue
        appointment = Appointment(
            id=b.id("appt"),
            location_id=b.catalog.location.id,
            client_id=client.id,
            service_id=service.id,
            status=status,
            starts_at=start,
            ends_at=end,
            source=b.rng.choices(("client_portal", "staff", "public"), (55, 35, 10))[0],
            created_at=start - timedelta(days=b.rng.choice((0, 0, 1, 1, 2, 3, 5, 7, 10))),
            staff_user_id=b.rng.choices(b.staff, weights=STAFF_WEIGHTS[: len(b.staff)])[0]
            if b.staff
            else None,
        )
        b.add(appointment)
        if status is AppointmentStatus.COMPLETED and b.rng.random() < 0.18:
            product_sale(b, client, end)
        if not releases:
            b.busy[resource.id].append((held_from, held_to))
            b.add(
                AppointmentResource(
                    id=b.id("res"),
                    appointment_id=appointment.id,
                    resource_id=resource.id,
                    reserved_from=held_from,
                    reserved_to=held_to,
                )
            )
        return appointment
    return None


def past_status(rng: random.Random) -> AppointmentStatus:
    return rng.choices(
        (
            AppointmentStatus.COMPLETED,
            AppointmentStatus.NO_SHOW,
            AppointmentStatus.CANCELED,
            AppointmentStatus.LATE_CANCELED,
        ),
        (86, 5, 6, 3),
    )[0]


def _seller(b: Builder, number: str) -> str | None:
    return b.staff[sum(map(ord, number)) % len(b.staff)] if b.staff else None


def build(db: TenantSession) -> dict[str, int]:
    rng = random.Random(42)
    now = datetime.now(timezone.utc)
    catalog = load_catalog(db)
    b = Builder(db, rng, now, catalog)
    for row in db.scalars(select(AppointmentResource)):
        b.busy[row.resource_id].append((row.reserved_from, row.reserved_to))
    for index, (first, last, title) in enumerate(SPECIALISTS, start=1):
        user_id = f"{PREFIX}user_{index:05d}"
        if db.get(UserAccount, user_id) is None:
            db.add(
                UserAccount(
                    id=user_id,
                    clerk_user_id=f"{PREFIX}clerk_{index:05d}",
                    email=f"{first.lower()}.{last.lower()}@example.invalid",
                    full_name=f"{first} {last}",
                )
            )
        b.add(
            OrganizationMembership(
                id=f"{PREFIX}membership_{index:05d}",
                user_id=user_id,
                role=OrganizationRole.SPECIALIST,
            )
        )
        b.add(
            StaffProfile(
                id=f"{PREFIX}staff_{index:05d}",
                location_id=catalog.location.id,
                user_id=user_id,
                display_name=f"{first} {last}",
                title=title,
            )
        )
        hourly, per_session, commission = PAY_RATES[(index - 1) % len(PAY_RATES)]
        b.add(
            StaffPayRate(
                id=f"{PREFIX}payrate_{index:05d}",
                user_id=user_id,
                hourly_rate_cents=hourly,
                session_rate_cents=per_session,
                commission_bps=commission,
            )
        )
        b.staff.append(user_id)
    db.flush()
    today = now.astimezone(catalog.tz).date()
    year_ago = today - timedelta(days=365)
    clients: list[tuple[Client, date]] = []
    for index in range(CLIENTS):
        joined = year_ago + timedelta(days=int(365 * (1 - (1 - rng.random()) ** 1.6)))
        postal, city, _ = weighted(rng, ZIPS)
        first, last = rng.choice(FIRST), rng.choice(LAST)
        age = rng.randint(22, 68)
        client = Client(
            id=b.id("client"),
            first_name=first,
            last_name=last,
            email=f"{first.lower()}.{last.lower()}.{index + 1}@example.invalid",
            phone=f"(407) 555-{rng.randint(1000, 9999)}" if rng.random() < 0.8 else "",
            postal_code=postal,
            city=city,
            date_of_birth=date(today.year - age, rng.randint(1, 12), rng.randint(1, 28)),
            status="active",
            home_location_id=catalog.location.id,
            created_at=b.local(joined, time(rng.randint(8, 19))),
        )
        b.add(client)
        clients.append((client, joined))
        persona = rng.random()
        if persona < 0.45:
            member(b, client, joined, today)
        elif persona < 0.70:
            packager(b, client, joined, today)
        else:
            for _ in range(rng.choice((1, 1, 1, 2, 3))):
                day = joined + timedelta(days=rng.randint(0, 20))
                if day < today:
                    visit(b, client, day, past_status(rng))
    leads(b, clients, year_ago, today)
    tasks(b, today)
    for model in INSERT_ORDER:
        group = [row for row in b.rows if isinstance(row, model)]
        for chunk in range(0, len(group), 2000):
            db.add_all(group[chunk : chunk + 2000])
            db.flush()
    return dict(b.seq)


def member(b: Builder, client: Client, joined: date, today: date) -> None:
    rng = b.rng
    plan = rng.choices(
        b.catalog.plans, weights=preference_weights(len(b.catalog.plans), (5, 3, 2))
    )[0]
    start = joined + timedelta(days=rng.randint(0, 14))
    if start >= today:
        return
    pace = rng.choice((0.35, 0.55, 0.75, 0.9))
    quiet_from = today - timedelta(days=rng.randint(30, 70)) if rng.random() < 0.1 else None
    membership = ClientMembership(
        id=b.id("member"),
        client_id=client.id,
        plan_id=plan.id,
        status=ClientMembershipStatus.ACTIVE,
        starts_on=start,
        status_reason="",
    )
    b.add(membership)
    period = start
    while period < today:
        at = b.local(period, time(9))
        failed = rng.random() < 0.02
        invoice(b, client, at, plan, failed=failed)
        if failed and (today - period).days < 25:
            membership.status = ClientMembershipStatus.PAST_DUE
            membership.status_reason = "Card declined at renewal"
        credits = plan.included_credits or 0
        credit(
            b,
            client,
            at,
            CreditEntryType.MEMBERSHIP_GRANT,
            credits,
            f"{plan.name} monthly credits",
            membership_id=membership.id,
        )
        used = 0
        target = min(credits, max(1, round(credits * pace * rng.uniform(0.6, 1.3))))
        for _ in range(target):
            day = period + timedelta(days=rng.randint(0, 29))
            if day >= today or (quiet_from and day >= quiet_from):
                continue
            appt = visit(b, client, day, past_status(rng))
            if appt is not None and appt.status in {
                AppointmentStatus.COMPLETED,
                AppointmentStatus.NO_SHOW,
                AppointmentStatus.LATE_CANCELED,
            }:
                used += 1
                credit(
                    b,
                    client,
                    appt.starts_at,
                    CreditEntryType.REDEMPTION,
                    -1,
                    "Session redeemed",
                    membership_id=membership.id,
                )
        next_period = period + timedelta(days=30)
        if next_period < today and credits - used > 0:
            credit(
                b,
                client,
                b.local(next_period, time(0, 5)),
                CreditEntryType.EXPIRATION,
                -(credits - used),
                "Unused monthly credits expired",
                membership_id=membership.id,
            )
        period = next_period
        if period < today and rng.random() < 0.04:
            membership.status = ClientMembershipStatus.CANCELED
            membership.ends_on = period
            membership.status_reason = rng.choice(
                ("Moved away", "Too expensive", "Not using it enough", "Schedule changed")
            )
            return
    membership.renews_on = period
    if membership.status is ClientMembershipStatus.ACTIVE and rng.random() < 0.04:
        membership.status = ClientMembershipStatus.PAUSED
        membership.status_reason = "Travelling"
    if membership.status is ClientMembershipStatus.ACTIVE and not quiet_from:
        for offset in range(0, 15):
            if rng.random() < pace * 0.3:
                visit(b, client, today + timedelta(days=offset), AppointmentStatus.CONFIRMED)


def packager(b: Builder, client: Client, joined: date, today: date) -> None:
    rng = b.rng
    bought = joined + timedelta(days=rng.randint(0, 10))
    for _ in range(rng.choice((1, 1, 1, 2))):
        if bought >= today:
            return
        offer = rng.choice(b.catalog.packages)
        at = b.local(bought, time(rng.randint(9, 19)))
        invoice(b, client, at, offer)
        package = ClientPackage(
            id=b.id("pkg"),
            client_id=client.id,
            package_offer_id=offer.id,
            credits_granted=offer.included_credits,
            issued_at=at,
            expires_at=at + timedelta(days=offer.valid_for_days),
        )
        b.add(package)
        credit(
            b,
            client,
            at,
            CreditEntryType.PACKAGE_GRANT,
            offer.included_credits,
            f"{offer.name} issued",
            client_package_id=package.id,
            modality_id=offer.modality_id,
        )
        span = min(offer.valid_for_days, 120)
        for _ in range(rng.randint(max(1, offer.included_credits - 3), offer.included_credits)):
            day = bought + timedelta(days=rng.randint(0, span))
            status = past_status(rng) if day < today else AppointmentStatus.CONFIRMED
            if day >= today + timedelta(days=14):
                continue
            appt = visit(b, client, day, status, offer.modality_id)
            if appt is not None and appt.status is AppointmentStatus.COMPLETED:
                credit(
                    b,
                    client,
                    appt.starts_at,
                    CreditEntryType.REDEMPTION,
                    -1,
                    "Session redeemed",
                    client_package_id=package.id,
                    modality_id=offer.modality_id,
                )
        bought += timedelta(days=rng.randint(60, 150))


def leads(b: Builder, clients: list[tuple[Client, date]], start: date, today: date) -> None:
    rng = b.rng
    converted = iter(c for c, _ in clients if rng.random() < 0.35)
    day = start
    while day <= today:
        for _ in range(rng.choice((0, 1, 1, 2))):
            source = weighted(rng, LEAD_SOURCES)[0]
            postal, city, _ = weighted(rng, ZIPS)
            created = b.local(day, time(rng.randint(7, 21), rng.randint(0, 59)))
            age = (today - day).days
            stage = rng.choices(
                ("won", "lost", "contacted", "trial_booked", "new"),
                (30, 30, 22, 8, 10 if age < 10 else 0),
            )[0]
            client = next(converted, None) if stage == "won" else None
            if stage == "won" and client is None:
                stage = "contacted"
            hours = rng.lognormvariate(math.log(3), 1.1)
            b.add(
                Lead(
                    id=b.id("lead"),
                    first_name=rng.choice(FIRST),
                    last_name=rng.choice(LAST),
                    email=f"lead{b.seq['lead']}@example.invalid",
                    postal_code=postal,
                    city=city,
                    source=source,
                    interest=rng.choice(INTERESTS),
                    location_id=b.catalog.location.id,
                    stage=stage,
                    created_at=created,
                    last_contacted_at=None if stage == "new" else created + timedelta(hours=hours),
                    next_follow_up_on=day + timedelta(days=rng.randint(2, 9))
                    if stage in {"contacted", "trial_booked"} and age < 21
                    else None,
                    converted_client_id=client.id if client else None,
                )
            )
        day += timedelta(days=1)


def tasks(b: Builder, today: date) -> None:
    resources = {r.id: r for _, rs in b.catalog.services for r in rs}
    for resource in resources.values():
        for week in range(1, 13):
            done = b.local(today - timedelta(weeks=week), time(7, 30))
            b.add(
                ResourceOperationTask(
                    id=b.id("task"),
                    location_id=resource.location_id,
                    resource_id=resource.id,
                    task_type=ResourceTaskType.SANITATION,
                    status=ResourceTaskStatus.COMPLETED,
                    priority=ResourceTaskPriority.ROUTINE,
                    title=f"Weekly deep clean: {resource.name}",
                    due_at=done,
                    started_at=done,
                    completed_at=done + timedelta(minutes=40),
                    completion_notes="Done",
                    created_at=done - timedelta(days=1),
                    updated_at=done,
                )
            )
        b.add(
            ResourceOperationTask(
                id=b.id("task"),
                location_id=resource.location_id,
                resource_id=resource.id,
                task_type=ResourceTaskType.INSPECTION,
                status=ResourceTaskStatus.OPEN,
                priority=ResourceTaskPriority.ROUTINE,
                title=f"Monthly inspection: {resource.name}",
                due_at=b.local(today + timedelta(days=3), time(8)),
            )
        )


def remove() -> int:
    """Delete generated rows as the schema owner, the only role allowed to pause the
    append-only triggers."""
    engine = create_engine(get_settings().schema_database_url)
    removed = 0
    with Session(engine) as db, db.begin():
        db.execute(
            text(f"SELECT set_config('{TENANT_SETTING}', :org, true)"), {"org": ORGANIZATION_ID}
        )
        for table in PROTECTED_TABLES:
            db.execute(text(f'ALTER TABLE "{table}" DISABLE TRIGGER USER'))
        removed = _delete_generated(db)
        removed += (
            db.execute(
                delete(UserAccount).where(UserAccount.id.startswith(PREFIX, autoescape=True))
            ).rowcount
            or 0
        )
        for table in PROTECTED_TABLES:
            db.execute(text(f'ALTER TABLE "{table}" ENABLE TRIGGER USER'))
    engine.dispose()
    return removed


def _delete_generated(db: Session) -> int:
    """Foreign keys live in migrations, not model metadata, so retry tables until clean."""
    removed = 0
    db.execute(
        update(Appointment)
        .where(
            Appointment.staff_user_id.startswith(PREFIX, autoescape=True),
            ~Appointment.id.startswith(PREFIX, autoescape=True),
        )
        .values(staff_user_id=None)
    )
    for _ in range(8):
        blocked = False
        for table in TenantBase.metadata.sorted_tables:
            columns = [
                c
                for c in table.columns
                if isinstance(c.type, String)
                and c.name.endswith("id")
                and c.name not in UNLINKED_COLUMNS
            ]
            if not columns:
                continue
            try:
                with db.begin_nested():
                    result = db.execute(
                        delete(table).where(
                            or_(*(c.startswith(PREFIX, autoescape=True) for c in columns))
                        )
                    )
                    removed += result.rowcount or 0
            except IntegrityError:
                blocked = True
        if not blocked:
            return removed
    raise RuntimeError("Could not remove every generated row")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--remove", action="store_true")
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args()
    session = SessionLocal()
    try:
        bind_session_to_organization(session, ORGANIZATION_ID)
        if args.remove or args.reset:
            print(f"Removed {remove()} generated rows")
        if not args.remove:
            if session.get(Client, f"{PREFIX}client_00001") is not None:
                print("Demo year already loaded; use --reset to regenerate")
            else:
                print("Loaded", build(session))
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


if __name__ == "__main__":
    main()
