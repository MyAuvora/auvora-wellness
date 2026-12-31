from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

from app import dependencies
from app.auth import VerifiedIdentity
from app.config import get_settings
from app.database import TenantSession, bind_session_to_organization
from app.models import (
    Appointment,
    AppointmentResource,
    BillingInterval,
    Client,
    ClientAccount,
    ClientFormSubmission,
    ClientMembership,
    ClientMembershipStatus,
    ClientPackage,
    ClientSafetyFlag,
    CommunicationChannel,
    CommunicationDirection,
    CommunicationKind,
    CommunicationMessage,
    CommunicationStatus,
    CommunicationThread,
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
    Modality,
    Organization,
    OrganizationMembership,
    OrganizationRole,
    PackageOffer,
    Payment,
    PaymentProvider,
    PaymentStatus,
    Refund,
    RefundStatus,
    Resource,
    ResourceOperationTask,
    ResourceTaskPriority,
    ResourceTaskStatus,
    ResourceTaskType,
    SafetyFlagSeverity,
    Service,
    UserAccount,
)

POSTGRES_TEST_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not POSTGRES_TEST_URL, reason="POSTGRES_TEST_DATABASE_URL is required"
)


def tenant_session_factory() -> sessionmaker[TenantSession]:
    if POSTGRES_TEST_URL is None:
        raise RuntimeError("POSTGRES_TEST_DATABASE_URL is required")
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    return sessionmaker(bind=engine, class_=TenantSession, expire_on_commit=False)


def add_financial_records(
    session: TenantSession,
    *,
    suffix: str,
    organization_id: str,
    client_id: str,
    location_id: str,
    modality_id: str,
    package_offer_id: str,
) -> None:
    invoice = Invoice(
        id=f"invoice_{suffix}",
        organization_id=organization_id,
        number=f"INV-{suffix.upper()}",
        client_id=client_id,
        location_id=location_id,
        status=InvoiceStatus.REFUNDED,
        currency="usd",
        subtotal_cents=19900,
        tax_cents=0,
        total_cents=19900,
        amount_paid_cents=19900,
        amount_refunded_cents=19900,
        idempotency_key=f"invoice:{suffix}",
    )
    session.add(invoice)
    session.flush()
    line = InvoiceLine(
        id=f"invoice_line_{suffix}",
        organization_id=organization_id,
        invoice_id=invoice.id,
        item_type=InvoiceItemType.PACKAGE,
        package_offer_id=package_offer_id,
        description="Recovery Pack",
        modality_id=modality_id,
        included_credits=3,
        valid_for_days=90,
        quantity=1,
        unit_amount_cents=19900,
        line_total_cents=19900,
    )
    payment = Payment(
        id=f"payment_{suffix}",
        organization_id=organization_id,
        invoice_id=invoice.id,
        provider=PaymentProvider.CASH,
        status=PaymentStatus.SUCCEEDED,
        amount_cents=19900,
        provider_payment_id=f"cash_{suffix}",
        idempotency_key=f"payment:{suffix}",
        processed_at=datetime.now(timezone.utc),
    )
    session.add_all([line, payment])
    session.flush()
    refund = Refund(
        id=f"refund_{suffix}",
        organization_id=organization_id,
        invoice_id=invoice.id,
        payment_id=payment.id,
        status=RefundStatus.SUCCEEDED,
        amount_cents=19900,
        provider_refund_id=f"manual_{suffix}",
        idempotency_key=f"refund:{suffix}",
        reason="PostgreSQL isolation test",
        processed_at=datetime.now(timezone.utc),
    )
    session.add(refund)
    session.flush()
    session.add(
        FinancialEvent(
            id=f"financial_event_{suffix}",
            organization_id=organization_id,
            invoice_id=invoice.id,
            refund_id=refund.id,
            subject=FinancialEventSubject.REFUND,
            event_type="refund.succeeded",
            idempotency_key=f"financial-event:{suffix}",
            detail='{"amount_cents":19900}',
        )
    )


def test_postgres_client_account_provisioning_is_concurrent_safe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_factory = tenant_session_factory()
    suffix = uuid4().hex[:8]
    organization_id = f"org_client_account_{suffix}"
    client_id = f"client_account_{suffix}"
    clerk_user_id = f"clerk_client_account_{suffix}"
    email = f"portal-{suffix}@example.com"

    with session_factory() as session:
        session.add(
            Organization(
                id=organization_id,
                name="Portal Tenant",
                slug=f"portal-tenant-{suffix}",
                clerk_organization_id=organization_id,
            )
        )
        session.commit()

    with session_factory() as session:
        bind_session_to_organization(session, organization_id)
        session.add(
            Client(
                id=client_id,
                first_name="Concurrent",
                last_name="Client",
                email=email,
            )
        )
        session.commit()

    identity = VerifiedIdentity(
        clerk_user_id=clerk_user_id,
        clerk_organization_id=organization_id,
        role=OrganizationRole.CLIENT,
        email=email,
        full_name="Concurrent Client",
    )
    monkeypatch.setattr(dependencies, "SessionLocal", session_factory)

    with ThreadPoolExecutor(max_workers=2) as executor:
        principals = list(
            executor.map(
                lambda _: dependencies.get_principal(
                    identity, Request({"type": "http", "headers": []}), get_settings()
                ),
                range(2),
            )
        )

    assert [principal.client_id for principal in principals] == [client_id, client_id]
    with session_factory() as session:
        bind_session_to_organization(session, organization_id)
        assert (
            session.scalar(
                select(func.count())
                .select_from(UserAccount)
                .where(UserAccount.clerk_user_id == clerk_user_id)
            )
            == 1
        )
        assert (
            session.scalar(
                select(func.count())
                .select_from(OrganizationMembership)
                .where(OrganizationMembership.organization_id == organization_id)
            )
            == 1
        )
        assert (
            session.scalar(
                select(func.count())
                .select_from(ClientAccount)
                .where(ClientAccount.organization_id == organization_id)
            )
            == 1
        )
        client_account_security = session.execute(
            text(
                "SELECT relrowsecurity, relforcerowsecurity, "
                "has_table_privilege(current_user, 'client_accounts', 'SELECT'), "
                "has_table_privilege(current_user, 'client_accounts', 'INSERT'), "
                "has_table_privilege(current_user, 'client_accounts', 'UPDATE'), "
                "has_table_privilege(current_user, 'client_accounts', 'DELETE') "
                "FROM pg_class WHERE relname = 'client_accounts'"
            )
        ).one()
        assert client_account_security == (True, True, True, True, False, False)


def test_postgres_communication_rls_grants_and_composite_constraints() -> None:
    session_factory = tenant_session_factory()
    suffix = uuid4().hex[:8]
    org_a = f"org_comm_a_{suffix}"
    org_b = f"org_comm_b_{suffix}"
    loc_a = f"loc_comm_a_{suffix}"
    loc_b = f"loc_comm_b_{suffix}"
    client_a = f"client_comm_a_{suffix}"
    client_b = f"client_comm_b_{suffix}"

    with session_factory() as session:
        session.add_all(
            [
                Organization(id=org_a, name="Communication Tenant A", slug=f"comm-a-{suffix}"),
                Organization(id=org_b, name="Communication Tenant B", slug=f"comm-b-{suffix}"),
            ]
        )
        session.commit()

    for organization_id, location_id, client_id, marker in (
        (org_a, loc_a, client_a, "a"),
        (org_b, loc_b, client_b, "b"),
    ):
        with session_factory() as session:
            bind_session_to_organization(session, organization_id)
            session.add(Location(id=location_id, name=f"Location {marker}", slug="main"))
            session.add(
                Client(
                    id=client_id,
                    first_name="Communication",
                    last_name=marker.upper(),
                    email=f"communication-{marker}-{suffix}@example.invalid",
                )
            )
            session.flush()
            thread = CommunicationThread(
                id=f"thread_comm_{marker}_{suffix}",
                client_id=client_id,
                location_id=location_id,
                subject=f"Thread {marker}",
            )
            session.add(thread)
            session.flush()
            session.add(
                CommunicationMessage(
                    id=f"message_comm_{marker}_{suffix}",
                    thread_id=thread.id,
                    client_id=client_id,
                    direction=CommunicationDirection.OUTBOUND,
                    channel=CommunicationChannel.EMAIL,
                    kind=CommunicationKind.MANUAL,
                    status=CommunicationStatus.QUEUED,
                    subject="Tenant test",
                    body="Tenant-scoped communication.",
                    recipient=f"communication-{marker}-{suffix}@example.invalid",
                )
            )
            session.commit()

    with session_factory() as session:
        bind_session_to_organization(session, org_a)
        assert session.scalar(select(func.count()).select_from(CommunicationThread)) == 1
        assert session.scalar(select(func.count()).select_from(CommunicationMessage)) == 1
        security_rows = session.execute(
            text(
                "SELECT relname, relrowsecurity, relforcerowsecurity, "
                "has_table_privilege(current_user, relname, 'SELECT'), "
                "has_table_privilege(current_user, relname, 'INSERT'), "
                "has_table_privilege(current_user, relname, 'UPDATE'), "
                "has_table_privilege(current_user, relname, 'DELETE') "
                "FROM pg_class WHERE relname IN "
                "('client_communication_preferences', 'communication_templates', "
                "'communication_threads', 'communication_messages') "
                "ORDER BY relname"
            )
        ).all()
        assert len(security_rows) == 4
        assert all(row[1:] == (True, True, True, True, True, True) for row in security_rows)

        session.add(
            CommunicationThread(
                id=f"thread_cross_{suffix}",
                organization_id=org_a,
                client_id=client_b,
                location_id=loc_a,
                subject="Invalid cross-tenant thread",
            )
        )
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()


def test_postgres_rls_and_resource_overlap() -> None:
    session_factory = tenant_session_factory()
    suffix = uuid4().hex[:8]
    org_a = f"org_pg_a_{suffix}"
    org_b = f"org_pg_b_{suffix}"

    with session_factory() as session:
        session.add_all(
            [
                Organization(id=org_a, name="Tenant A", slug=f"tenant-a-{suffix}"),
                Organization(id=org_b, name="Tenant B", slug=f"tenant-b-{suffix}"),
            ]
        )
        session.commit()

    with session_factory() as session:
        bind_session_to_organization(session, org_a)
        location = Location(id=f"loc_a_{suffix}", name="Location A", slug="main")
        modality = Modality(id=f"mod_a_{suffix}", key="float", name="Float")
        service = Service(
            id=f"svc_a_{suffix}",
            location_id=location.id,
            modality_id=modality.id,
            name="Float Session",
            duration_minutes=60,
        )
        resource = Resource(
            id=f"res_a_{suffix}",
            location_id=location.id,
            modality_id=modality.id,
            name="Float Room",
        )
        client = Client(
            id=f"client_a_{suffix}",
            first_name="Alice",
            last_name="Recovery",
            email=f"alice-{suffix}@example.com",
        )
        session.add_all([location, modality, service, resource, client])
        session.flush()
        session.add(
            ResourceOperationTask(
                id=f"resource_task_a_{suffix}",
                location_id=location.id,
                resource_id=resource.id,
                task_type=ResourceTaskType.SANITATION,
                status=ResourceTaskStatus.OPEN,
                priority=ResourceTaskPriority.HIGH,
                title="Sanitize float room",
                blocks_booking=True,
            )
        )
        form_template = FormTemplate(
            id=f"form_a_{suffix}",
            location_id=location.id,
            modality_id=modality.id,
            name="Float Safety",
            kind=FormKind.SAFETY_SCREENING,
            version=1,
            required_before_booking=True,
        )
        membership_plan = MembershipPlan(
            id=f"plan_a_{suffix}",
            modality_id=modality.id,
            name="Float Monthly",
            price_cents=9900,
            billing_interval=BillingInterval.MONTHLY,
            included_credits=2,
        )
        package_offer = PackageOffer(
            id=f"package_a_{suffix}",
            name="Recovery Pack",
            price_cents=19900,
            included_credits=3,
            valid_for_days=90,
        )
        session.add_all([form_template, membership_plan, package_offer])
        session.flush()
        membership = ClientMembership(
            id=f"membership_a_{suffix}",
            client_id=client.id,
            plan_id=membership_plan.id,
            status=ClientMembershipStatus.ACTIVE,
            starts_on=datetime.now(timezone.utc).date(),
        )
        client_package = ClientPackage(
            id=f"client_package_a_{suffix}",
            client_id=client.id,
            package_offer_id=package_offer.id,
            credits_granted=3,
            expires_at=datetime.now(timezone.utc) + timedelta(days=90),
        )
        session.add_all([membership, client_package])
        session.flush()
        session.add_all(
            [
                ClientFormSubmission(
                    id=f"submission_a_{suffix}",
                    client_id=client.id,
                    template_id=form_template.id,
                    template_version=1,
                ),
                ClientSafetyFlag(
                    id=f"flag_a_{suffix}",
                    client_id=client.id,
                    modality_id=modality.id,
                    severity=SafetyFlagSeverity.WARNING,
                    reason="Tenant A warning",
                ),
                CreditLedgerEntry(
                    id=f"credit_a_{suffix}",
                    client_id=client.id,
                    modality_id=modality.id,
                    membership_id=membership.id,
                    entry_type=CreditEntryType.MEMBERSHIP_GRANT,
                    amount=2,
                    reason="Tenant A grant",
                    reference_key=f"membership:{membership.id}:initial",
                ),
            ]
        )
        add_financial_records(
            session,
            suffix=f"a_{suffix}",
            organization_id=org_a,
            client_id=client.id,
            location_id=location.id,
            modality_id=modality.id,
            package_offer_id=package_offer.id,
        )
        session.commit()

    with session_factory() as session:
        bind_session_to_organization(session, org_b)
        location_b = Location(id=f"loc_b_{suffix}", name="Location B", slug="main")
        modality_b = Modality(id=f"mod_b_{suffix}", key="sauna", name="Sauna")
        client_b = Client(
            id=f"client_b_{suffix}",
            first_name="Bob",
            last_name="Recovery",
            email=f"bob-{suffix}@example.com",
        )
        resource_b = Resource(
            id=f"res_b_{suffix}",
            location_id=location_b.id,
            modality_id=modality_b.id,
            name="Sauna Cabin",
        )
        session.add_all([location_b, modality_b, client_b, resource_b])
        session.flush()
        session.add(
            ResourceOperationTask(
                id=f"resource_task_b_{suffix}",
                location_id=location_b.id,
                resource_id=resource_b.id,
                task_type=ResourceTaskType.INSPECTION,
                status=ResourceTaskStatus.OPEN,
                title="Inspect sauna cabin",
            )
        )
        form_template_b = FormTemplate(
            id=f"form_b_{suffix}",
            location_id=location_b.id,
            modality_id=modality_b.id,
            name="Sauna Safety",
            kind=FormKind.SAFETY_SCREENING,
            version=1,
            required_before_booking=True,
        )
        membership_plan_b = MembershipPlan(
            id=f"plan_b_{suffix}",
            modality_id=modality_b.id,
            name="Sauna Monthly",
            price_cents=5900,
            billing_interval=BillingInterval.MONTHLY,
            included_credits=2,
        )
        package_offer_b = PackageOffer(
            id=f"package_b_{suffix}",
            modality_id=modality_b.id,
            name="Sauna Pack",
            price_cents=12900,
            included_credits=3,
            valid_for_days=60,
        )
        session.add_all([form_template_b, membership_plan_b, package_offer_b])
        session.flush()
        membership_b = ClientMembership(
            id=f"membership_b_{suffix}",
            client_id=client_b.id,
            plan_id=membership_plan_b.id,
            status=ClientMembershipStatus.ACTIVE,
            starts_on=datetime.now(timezone.utc).date(),
        )
        client_package_b = ClientPackage(
            id=f"client_package_b_{suffix}",
            client_id=client_b.id,
            package_offer_id=package_offer_b.id,
            credits_granted=3,
            expires_at=datetime.now(timezone.utc) + timedelta(days=60),
        )
        session.add_all([membership_b, client_package_b])
        session.flush()
        session.add_all(
            [
                ClientFormSubmission(
                    id=f"submission_b_{suffix}",
                    client_id=client_b.id,
                    template_id=form_template_b.id,
                    template_version=1,
                ),
                ClientSafetyFlag(
                    id=f"flag_b_{suffix}",
                    client_id=client_b.id,
                    modality_id=modality_b.id,
                    severity=SafetyFlagSeverity.BLOCK,
                    reason="Tenant B block",
                ),
                CreditLedgerEntry(
                    id=f"credit_b_{suffix}",
                    client_id=client_b.id,
                    modality_id=modality_b.id,
                    entry_type=CreditEntryType.ADJUSTMENT,
                    amount=1,
                    reason="Tenant B credit",
                    reference_key=f"adjustment:{suffix}",
                ),
            ]
        )
        add_financial_records(
            session,
            suffix=f"b_{suffix}",
            organization_id=org_b,
            client_id=client_b.id,
            location_id=location_b.id,
            modality_id=modality_b.id,
            package_offer_id=package_offer_b.id,
        )
        session.commit()

    with session_factory() as session:
        bind_session_to_organization(session, org_a)
        visible_clients = session.execute(select(Client.id)).scalars().all()
        assert visible_clients == [f"client_a_{suffix}"]
        raw_clients = session.execute(text("SELECT id FROM clients ORDER BY id")).scalars().all()
        assert raw_clients == [f"client_a_{suffix}"]
        assert session.execute(select(ResourceOperationTask.id)).scalars().all() == [
            f"resource_task_a_{suffix}"
        ]
        raw_resource_tasks = (
            session.execute(text("SELECT id FROM resource_operation_tasks ORDER BY id"))
            .scalars()
            .all()
        )
        assert raw_resource_tasks == [f"resource_task_a_{suffix}"]
        assert session.execute(select(FormTemplate.id)).scalars().all() == [f"form_a_{suffix}"]
        assert session.execute(select(ClientFormSubmission.id)).scalars().all() == [
            f"submission_a_{suffix}"
        ]
        assert session.execute(select(ClientSafetyFlag.id)).scalars().all() == [f"flag_a_{suffix}"]
        assert session.execute(select(MembershipPlan.id)).scalars().all() == [f"plan_a_{suffix}"]
        assert session.execute(select(PackageOffer.id)).scalars().all() == [f"package_a_{suffix}"]
        assert session.execute(select(ClientMembership.id)).scalars().all() == [
            f"membership_a_{suffix}"
        ]
        assert session.execute(select(ClientPackage.id)).scalars().all() == [
            f"client_package_a_{suffix}"
        ]
        assert session.execute(select(CreditLedgerEntry.id)).scalars().all() == [
            f"credit_a_{suffix}"
        ]
        raw_credits = (
            session.execute(text("SELECT id FROM credit_ledger_entries ORDER BY id"))
            .scalars()
            .all()
        )
        assert raw_credits == [f"credit_a_{suffix}"]
        assert session.execute(select(Invoice.id)).scalars().all() == [f"invoice_a_{suffix}"]
        assert session.execute(select(InvoiceLine.id)).scalars().all() == [
            f"invoice_line_a_{suffix}"
        ]
        assert session.execute(select(Payment.id)).scalars().all() == [f"payment_a_{suffix}"]
        assert session.execute(select(Refund.id)).scalars().all() == [f"refund_a_{suffix}"]
        assert session.execute(select(FinancialEvent.id)).scalars().all() == [
            f"financial_event_a_{suffix}"
        ]
        financial_privileges = session.execute(
            text(
                "SELECT "
                "has_table_privilege(current_user, 'invoice_lines', 'UPDATE'), "
                "has_table_privilege(current_user, 'invoice_lines', 'DELETE'), "
                "has_table_privilege(current_user, 'financial_events', 'UPDATE'), "
                "has_table_privilege(current_user, 'financial_events', 'DELETE'), "
                "has_table_privilege(current_user, 'invoices', 'DELETE'), "
                "has_table_privilege(current_user, 'payments', 'DELETE'), "
                "has_table_privilege(current_user, 'refunds', 'DELETE')"
            )
        ).one()
        assert financial_privileges == (False, False, False, False, False, False, False)
        ledger_privileges = session.execute(
            text(
                "SELECT "
                "has_table_privilege(current_user, 'credit_ledger_entries', 'UPDATE'), "
                "has_table_privilege(current_user, 'credit_ledger_entries', 'DELETE')"
            )
        ).one()
        assert ledger_privileges == (False, False)
        ledger_triggers = (
            session.execute(
                text(
                    "SELECT tgname FROM pg_trigger "
                    "WHERE tgrelid = 'credit_ledger_entries'::regclass "
                    "AND NOT tgisinternal ORDER BY tgname"
                )
            )
            .scalars()
            .all()
        )
        assert "credit_ledger_entries_append_only" in ledger_triggers
        raw_flags = (
            session.execute(text("SELECT id FROM client_safety_flags ORDER BY id")).scalars().all()
        )
        assert raw_flags == [f"flag_a_{suffix}"]
        commerce_rls = session.execute(
            text(
                "SELECT relname, relrowsecurity, relforcerowsecurity "
                "FROM pg_class WHERE relname = ANY(:tables) ORDER BY relname"
            ),
            {
                "tables": [
                    "client_memberships",
                    "client_packages",
                    "credit_ledger_entries",
                    "financial_events",
                    "invoice_lines",
                    "invoices",
                    "membership_plans",
                    "package_offers",
                    "payments",
                    "refunds",
                ]
            },
        ).all()
        assert commerce_rls == [
            ("client_memberships", True, True),
            ("client_packages", True, True),
            ("credit_ledger_entries", True, True),
            ("financial_events", True, True),
            ("invoice_lines", True, True),
            ("invoices", True, True),
            ("membership_plans", True, True),
            ("package_offers", True, True),
            ("payments", True, True),
            ("refunds", True, True),
        ]
        resource_task_security = session.execute(
            text(
                "SELECT relrowsecurity, relforcerowsecurity, "
                "has_table_privilege(current_user, 'resource_operation_tasks', 'SELECT'), "
                "has_table_privilege(current_user, 'resource_operation_tasks', 'INSERT'), "
                "has_table_privilege(current_user, 'resource_operation_tasks', 'UPDATE'), "
                "has_table_privilege(current_user, 'resource_operation_tasks', 'DELETE') "
                "FROM pg_class WHERE relname = 'resource_operation_tasks'"
            )
        ).one()
        assert resource_task_security == (True, True, True, True, True, True)
        with pytest.raises(ProgrammingError):
            session.execute(
                text("UPDATE financial_events SET detail = '{}' WHERE id = :id"),
                {"id": f"financial_event_a_{suffix}"},
            )
        session.rollback()
        bind_session_to_organization(session, org_a)
        with pytest.raises(ProgrammingError):
            session.execute(
                text("DELETE FROM invoices WHERE id = :id"),
                {"id": f"invoice_a_{suffix}"},
            )
        session.rollback()
        bind_session_to_organization(session, org_a)
        with pytest.raises(ProgrammingError):
            session.execute(
                text("UPDATE credit_ledger_entries SET reason = 'tampered' WHERE id = :id"),
                {"id": f"credit_a_{suffix}"},
            )
        session.rollback()
        bind_session_to_organization(session, org_a)
        with pytest.raises(ProgrammingError):
            session.execute(
                text("DELETE FROM credit_ledger_entries WHERE id = :id"),
                {"id": f"credit_a_{suffix}"},
            )
        session.rollback()
        bind_session_to_organization(session, org_a)
        ledger_state = session.execute(
            text("SELECT amount, reason FROM credit_ledger_entries WHERE id = :id"),
            {"id": f"credit_a_{suffix}"},
        ).one()
        assert ledger_state == (2, "Tenant A grant")
        with pytest.raises(ProgrammingError):
            session.execute(
                text(
                    "INSERT INTO clients "
                    "(id, organization_id, first_name, last_name, email, phone, status, notes, "
                    "created_at) VALUES "
                    "(:id, :organization_id, 'Blocked', 'Write', :email, '', 'ACTIVE', '', now())"
                ),
                {
                    "id": f"blocked_{suffix}",
                    "organization_id": org_b,
                    "email": f"blocked-{suffix}@example.com",
                },
            )
            session.commit()
        session.rollback()
        with pytest.raises(ProgrammingError):
            session.execute(
                text(
                    "INSERT INTO client_safety_flags "
                    "(id, organization_id, client_id, severity, reason, active, "
                    "created_by_user_id, created_at) VALUES "
                    "(:id, :organization_id, :client_id, 'BLOCK', "
                    "'Blocked write', true, 'test', now())"
                ),
                {
                    "id": f"blocked_flag_{suffix}",
                    "organization_id": org_b,
                    "client_id": f"client_b_{suffix}",
                },
            )
            session.commit()
        session.rollback()
        with pytest.raises(ProgrammingError):
            session.execute(
                text(
                    "INSERT INTO credit_ledger_entries "
                    "(id, organization_id, client_id, entry_type, amount, reason, "
                    "reference_key, created_at) VALUES "
                    "(:id, :organization_id, :client_id, 'ADJUSTMENT', 1, "
                    "'Blocked credit write', :reference_key, now())"
                ),
                {
                    "id": f"blocked_credit_{suffix}",
                    "organization_id": org_b,
                    "client_id": f"client_b_{suffix}",
                    "reference_key": f"blocked:{suffix}",
                },
            )
            session.commit()
        session.rollback()
        bind_session_to_organization(session, org_a)
        with pytest.raises(ProgrammingError):
            session.execute(
                text(
                    "INSERT INTO invoices "
                    "(id, organization_id, number, client_id, location_id, status, currency, "
                    "subtotal_cents, tax_cents, total_cents, amount_paid_cents, "
                    "amount_refunded_cents, idempotency_key, note, created_at, updated_at) VALUES "
                    "(:id, :organization_id, :number, :client_id, :location_id, 'OPEN', 'usd', "
                    "1000, 0, 1000, 0, 0, :idempotency_key, '', now(), now())"
                ),
                {
                    "id": f"blocked_invoice_{suffix}",
                    "organization_id": org_b,
                    "number": f"INV-BLOCKED-{suffix}",
                    "client_id": f"client_b_{suffix}",
                    "location_id": f"loc_b_{suffix}",
                    "idempotency_key": f"blocked-invoice:{suffix}",
                },
            )
            session.commit()
        session.rollback()
        bind_session_to_organization(session, org_a)
        session.add(
            ResourceOperationTask(
                id=f"blocked_resource_task_{suffix}",
                location_id=f"loc_a_{suffix}",
                resource_id=f"res_b_{suffix}",
                task_type=ResourceTaskType.REPAIR,
                status=ResourceTaskStatus.OPEN,
                title="Cross-tenant repair",
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

    start = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=1)
    with session_factory() as session:
        bind_session_to_organization(session, org_a)
        first = Appointment(
            id=f"appt_1_{suffix}",
            location_id=f"loc_a_{suffix}",
            client_id=f"client_a_{suffix}",
            service_id=f"svc_a_{suffix}",
            starts_at=start,
            ends_at=start + timedelta(hours=1),
        )
        first.reservations.append(
            AppointmentResource(
                id=f"reservation_1_{suffix}",
                resource_id=f"res_a_{suffix}",
                reserved_from=start,
                reserved_to=start + timedelta(hours=1, minutes=15),
            )
        )
        session.add(first)
        session.commit()

        second = Appointment(
            id=f"appt_2_{suffix}",
            location_id=f"loc_a_{suffix}",
            client_id=f"client_a_{suffix}",
            service_id=f"svc_a_{suffix}",
            starts_at=start + timedelta(hours=1),
            ends_at=start + timedelta(hours=2),
        )
        second.reservations.append(
            AppointmentResource(
                id=f"reservation_2_{suffix}",
                resource_id=f"res_a_{suffix}",
                reserved_from=start + timedelta(hours=1),
                reserved_to=start + timedelta(hours=2, minutes=15),
            )
        )
        session.add(second)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
