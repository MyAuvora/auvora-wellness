from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.database import TenantSession, bind_session_to_organization
from app.main import app
from app.models import (
    Appointment,
    AppointmentResource,
    AppointmentStatus,
    BillingInterval,
    Client,
    ClientMembership,
    ClientMembershipStatus,
    CommunicationChannel,
    CommunicationDirection,
    CommunicationKind,
    CommunicationMessage,
    CommunicationStatus,
    CommunicationThread,
    CreditEntryType,
    CreditLedgerEntry,
    Invoice,
    InvoiceStatus,
    Location,
    LocationHours,
    MembershipPlan,
    Modality,
    OrganizationMembership,
    OrganizationRole,
    Payment,
    PaymentProvider,
    PaymentStatus,
    Refund,
    RefundStatus,
    Resource,
    ResourceKind,
    ResourceOperationTask,
    ResourceStatus,
    ResourceTaskPriority,
    ResourceTaskStatus,
    ResourceTaskType,
    Service,
    StaffProfile,
    UserAccount,
)


def development_headers(
    organization_id: str = "org_a",
    role: str = "owner",
    user_id: str | None = None,
) -> dict[str, str]:
    return {
        "X-Auvora-Dev-Organization": organization_id,
        "X-Auvora-Dev-Role": role,
        "X-Auvora-Dev-User": user_id or f"dev_{role}",
    }


def add_location_b(
    seeded_factory: sessionmaker[TenantSession],
    report_start: datetime,
) -> None:
    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        session.add(
            Location(
                id="loc_a2",
                organization_id="org_a",
                name="Maitland",
                slug="maitland",
                timezone="America/Los_Angeles",
            )
        )
        session.flush()
        session.add_all(
            [
                LocationHours(
                    id=f"hours_a2_{day}",
                    organization_id="org_a",
                    location_id="loc_a2",
                    day_of_week=day,
                    opens_at=time(9),
                    closes_at=time(17),
                )
                for day in range(7)
            ]
        )
        session.add(
            Modality(
                id="mod_a2",
                organization_id="org_a",
                key="sauna",
                name="Infrared Sauna",
                accent_color="#A06745",
            )
        )
        session.flush()
        session.add_all(
            [
                Service(
                    id="svc_a2",
                    organization_id="org_a",
                    location_id="loc_a2",
                    modality_id="mod_a2",
                    name="Infrared Sauna",
                    duration_minutes=40,
                    setup_buffer_minutes=5,
                    turnaround_buffer_minutes=10,
                    price_cents=3900,
                ),
                Resource(
                    id="res_a2",
                    organization_id="org_a",
                    location_id="loc_a2",
                    modality_id="mod_a2",
                    name="Sauna Cabin",
                    kind=ResourceKind.EQUIPMENT,
                    status=ResourceStatus.AVAILABLE,
                ),
                Client(
                    id="client_a2",
                    organization_id="org_a",
                    first_name="Taylor",
                    last_name="Reed",
                    email="taylor@example.invalid",
                    home_location_id="loc_a2",
                ),
            ]
        )
        session.flush()
        session.add_all(
            [
                Appointment(
                    id="appointment_a2",
                    organization_id="org_a",
                    location_id="loc_a2",
                    client_id="client_a2",
                    service_id="svc_a2",
                    status=AppointmentStatus.COMPLETED,
                    starts_at=report_start + timedelta(hours=4),
                    ends_at=report_start + timedelta(hours=4, minutes=40),
                ),
                Appointment(
                    id="appointment_a2_prior_local_day",
                    organization_id="org_a",
                    location_id="loc_a2",
                    client_id="client_a2",
                    service_id="svc_a2",
                    status=AppointmentStatus.COMPLETED,
                    starts_at=report_start - timedelta(hours=8),
                    ends_at=report_start - timedelta(hours=7, minutes=20),
                ),
            ]
        )
        session.commit()


def add_report_records(
    seeded_factory: sessionmaker[TenantSession],
    report_start: datetime,
) -> None:
    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        session.add_all(
            [
                Client(
                    id="client_new",
                    organization_id="org_a",
                    first_name="New",
                    last_name="Client",
                    email="new@example.invalid",
                    home_location_id="loc_a",
                ),
                Client(
                    id="client_unassigned",
                    organization_id="org_a",
                    first_name="No",
                    last_name="Home",
                    email="no-home@example.invalid",
                    home_location_id=None,
                ),
            ]
        )
        session.flush()
        appointments = [
            Appointment(
                id="appointment_prior",
                organization_id="org_a",
                location_id="loc_a",
                client_id="client_a",
                service_id="svc_a",
                status=AppointmentStatus.COMPLETED,
                starts_at=report_start - timedelta(days=10),
                ends_at=report_start - timedelta(days=10) + timedelta(hours=1),
            ),
            Appointment(
                id="appointment_completed",
                organization_id="org_a",
                location_id="loc_a",
                client_id="client_a",
                service_id="svc_a",
                status=AppointmentStatus.COMPLETED,
                starts_at=report_start,
                ends_at=report_start + timedelta(hours=1),
            ),
            Appointment(
                id="appointment_new",
                organization_id="org_a",
                location_id="loc_a",
                client_id="client_new",
                service_id="svc_a",
                status=AppointmentStatus.COMPLETED,
                starts_at=report_start + timedelta(hours=2),
                ends_at=report_start + timedelta(hours=3),
            ),
            Appointment(
                id="appointment_no_show",
                organization_id="org_a",
                location_id="loc_a",
                client_id="client_new",
                service_id="svc_a",
                status=AppointmentStatus.NO_SHOW,
                starts_at=report_start + timedelta(hours=4),
                ends_at=report_start + timedelta(hours=5),
            ),
        ]
        session.add_all(appointments)
        session.flush()
        session.add_all(
            [
                AppointmentResource(
                    id="reservation_completed",
                    organization_id="org_a",
                    appointment_id="appointment_completed",
                    resource_id="res_a",
                    reserved_from=report_start - timedelta(minutes=10),
                    reserved_to=report_start + timedelta(hours=1, minutes=20),
                ),
                AppointmentResource(
                    id="reservation_new",
                    organization_id="org_a",
                    appointment_id="appointment_no_show",
                    resource_id="res_a",
                    reserved_from=report_start + timedelta(hours=3, minutes=50),
                    reserved_to=report_start + timedelta(hours=5, minutes=20),
                ),
            ]
        )
        session.add_all(
            [
                MembershipPlan(
                    id="plan_report",
                    organization_id="org_a",
                    modality_id=None,
                    name="Recovery Monthly",
                    price_cents=12900,
                    billing_interval=BillingInterval.MONTHLY,
                    included_credits=4,
                ),
                ResourceOperationTask(
                    id="task_report",
                    organization_id="org_a",
                    location_id="loc_a",
                    resource_id="res_a",
                    appointment_id=None,
                    task_type=ResourceTaskType.MAINTENANCE,
                    status=ResourceTaskStatus.OPEN,
                    priority=ResourceTaskPriority.HIGH,
                    title="Inspect pump",
                    blocks_booking=True,
                ),
            ]
        )
        session.flush()
        session.add_all(
            [
                ClientMembership(
                    id="membership_report",
                    organization_id="org_a",
                    client_id="client_a",
                    plan_id="plan_report",
                    status=ClientMembershipStatus.ACTIVE,
                    starts_on=report_start.date() - timedelta(days=30),
                    renews_on=report_start.date() + timedelta(days=1),
                ),
                ClientMembership(
                    id="membership_unassigned",
                    organization_id="org_a",
                    client_id="client_unassigned",
                    plan_id="plan_report",
                    status=ClientMembershipStatus.ACTIVE,
                    starts_on=report_start.date() - timedelta(days=30),
                    renews_on=report_start.date() + timedelta(days=1),
                ),
                CreditLedgerEntry(
                    id="credit_grant",
                    organization_id="org_a",
                    client_id="client_a",
                    modality_id=None,
                    membership_id="membership_report",
                    client_package_id=None,
                    entry_type=CreditEntryType.MEMBERSHIP_GRANT,
                    amount=4,
                    reason="Monthly grant",
                    reference_key="report:grant",
                ),
                CreditLedgerEntry(
                    id="credit_use",
                    organization_id="org_a",
                    client_id="client_a",
                    modality_id=None,
                    membership_id="membership_report",
                    client_package_id=None,
                    entry_type=CreditEntryType.REDEMPTION,
                    amount=-1,
                    reason="Appointment",
                    reference_key="report:use",
                ),
                CreditLedgerEntry(
                    id="credit_unassigned",
                    organization_id="org_a",
                    client_id="client_unassigned",
                    modality_id=None,
                    membership_id="membership_unassigned",
                    client_package_id=None,
                    entry_type=CreditEntryType.MEMBERSHIP_GRANT,
                    amount=2,
                    reason="Monthly grant",
                    reference_key="report:unassigned",
                ),
                Invoice(
                    id="invoice_report",
                    organization_id="org_a",
                    number="INV-REPORT",
                    client_id="client_a",
                    location_id="loc_a",
                    status=InvoiceStatus.PARTIALLY_REFUNDED,
                    subtotal_cents=10000,
                    tax_cents=0,
                    total_cents=10000,
                    amount_paid_cents=10000,
                    amount_refunded_cents=2500,
                    idempotency_key="invoice:report",
                ),
                CommunicationThread(
                    id="thread_report",
                    organization_id="org_a",
                    client_id="client_a",
                    location_id="loc_a",
                    subject="Report thread",
                    last_message_at=report_start,
                ),
            ]
        )
        session.flush()
        session.add_all(
            [
                Payment(
                    id="payment_report",
                    organization_id="org_a",
                    invoice_id="invoice_report",
                    provider=PaymentProvider.CASH,
                    status=PaymentStatus.SUCCEEDED,
                    amount_cents=10000,
                    provider_payment_id=None,
                    idempotency_key="payment:report",
                    processed_at=report_start,
                ),
                Refund(
                    id="refund_report",
                    organization_id="org_a",
                    invoice_id="invoice_report",
                    payment_id="payment_report",
                    status=RefundStatus.SUCCEEDED,
                    amount_cents=2500,
                    provider_refund_id=None,
                    idempotency_key="refund:report",
                    reason="Courtesy refund",
                    processed_at=report_start + timedelta(minutes=5),
                ),
                CommunicationMessage(
                    id="message_delivered",
                    organization_id="org_a",
                    thread_id="thread_report",
                    client_id="client_a",
                    appointment_id=None,
                    template_id=None,
                    direction=CommunicationDirection.OUTBOUND,
                    channel=CommunicationChannel.EMAIL,
                    kind=CommunicationKind.MANUAL,
                    status=CommunicationStatus.DELIVERED,
                    subject="Delivered",
                    body="Delivered message",
                    recipient="maya@example.invalid",
                    scheduled_for=report_start,
                    created_at=report_start,
                ),
                CommunicationMessage(
                    id="message_failed",
                    organization_id="org_a",
                    thread_id="thread_report",
                    client_id="client_a",
                    appointment_id=None,
                    template_id=None,
                    direction=CommunicationDirection.OUTBOUND,
                    channel=CommunicationChannel.SMS,
                    kind=CommunicationKind.MANUAL,
                    status=CommunicationStatus.FAILED,
                    subject="",
                    body="Failed message",
                    recipient="+14075550100",
                    scheduled_for=report_start,
                    created_at=report_start,
                ),
            ]
        )
        session.commit()


def add_manager(seeded_factory: sessionmaker[TenantSession]) -> None:
    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        session.add(
            UserAccount(
                id="user_report_manager",
                clerk_user_id="dev_report_manager",
                email="manager@example.invalid",
                full_name="Report Manager",
            )
        )
        session.flush()
        session.add_all(
            [
                OrganizationMembership(
                    id="organization_membership_report_manager",
                    organization_id="org_a",
                    user_id="user_report_manager",
                    role=OrganizationRole.MANAGER,
                ),
                StaffProfile(
                    id="staff_report_manager",
                    organization_id="org_a",
                    location_id="loc_a",
                    user_id="user_report_manager",
                    display_name="Report Manager",
                ),
            ]
        )
        session.commit()


def test_insights_aggregate_authoritative_records_and_isolate_tenants(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    report_start = datetime.now(timezone.utc).replace(hour=14, minute=0, second=0, microsecond=0)
    add_location_b(seeded_factory, report_start)
    add_report_records(seeded_factory, report_start)

    with seeded_factory() as session:
        bind_session_to_organization(session, "org_b")
        session.add(
            Invoice(
                id="invoice_other_tenant",
                organization_id="org_b",
                number="INV-OTHER",
                client_id="client_b",
                location_id="loc_b",
                status=InvoiceStatus.PAID,
                subtotal_cents=90000,
                tax_cents=0,
                total_cents=90000,
                amount_paid_cents=90000,
                amount_refunded_cents=0,
                idempotency_key="invoice:other",
            )
        )
        session.flush()
        session.add(
            Payment(
                id="payment_other_tenant",
                organization_id="org_b",
                invoice_id="invoice_other_tenant",
                provider=PaymentProvider.CASH,
                status=PaymentStatus.SUCCEEDED,
                amount_cents=90000,
                provider_payment_id=None,
                idempotency_key="payment:other",
                processed_at=report_start,
            )
        )
        session.commit()

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/reports/insights",
            params={
                "start_date": report_start.date().isoformat(),
                "end_date": report_start.date().isoformat(),
            },
            headers=development_headers(),
        )

    assert response.status_code == 200
    report = response.json()
    assert report["financial"] == {
        "gross_revenue_cents": 10000,
        "refunds_cents": 2500,
        "net_revenue_cents": 7500,
        "successful_payments": 1,
    }
    assert report["appointments"] == {
        "total": 4,
        "completed": 3,
        "canceled": 0,
        "no_show": 1,
        "completion_rate": 75.0,
        "utilization_rate": 7.5,
    }
    assert report["clients"] == {
        "clients_seen": 3,
        "new_clients": 1,
        "returning_clients": 2,
        "returning_rate": 66.7,
    }
    assert report["memberships"] == {
        "active_memberships": 2,
        "estimated_monthly_recurring_cents": 25800,
        "outstanding_credits": 5,
    }
    assert report["communications"] == {
        "outbound": 2,
        "delivered": 1,
        "failed": 1,
        "delivery_rate": 50.0,
    }
    assert report["operations"] == {
        "resources": 2,
        "resources_needing_attention": 0,
        "open_blocking_tasks": 1,
    }
    assert {location["id"] for location in report["locations"]} == {"loc_a", "loc_a2"}
    assert sum(point["net_revenue_cents"] for point in report["trend"]) == 7500
    assert {item["modality_name"] for item in report["modality_performance"]} == {
        "Float Therapy",
        "Infrared Sauna",
    }


def test_insights_respect_location_filter_and_manager_assignments(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    report_start = datetime.now(timezone.utc).replace(hour=14, minute=0, second=0, microsecond=0)
    add_location_b(seeded_factory, report_start)
    add_report_records(seeded_factory, report_start)
    add_manager(seeded_factory)
    params = {
        "start_date": report_start.date().isoformat(),
        "end_date": report_start.date().isoformat(),
    }

    with TestClient(app) as client:
        owner_location = client.get(
            "/api/v1/reports/insights",
            params={**params, "location_id": "loc_a"},
            headers=development_headers(),
        )
        manager = client.get(
            "/api/v1/reports/insights",
            params=params,
            headers=development_headers(role="manager", user_id="dev_report_manager"),
        )
        forbidden_location = client.get(
            "/api/v1/reports/insights",
            params={**params, "location_id": "loc_a2"},
            headers=development_headers(role="manager", user_id="dev_report_manager"),
        )

    assert owner_location.status_code == 200
    assert owner_location.json()["appointments"]["total"] == 3
    assert owner_location.json()["memberships"]["active_memberships"] == 1
    assert owner_location.json()["selected_location_id"] == "loc_a"
    assert {item["id"] for item in owner_location.json()["locations"]} == {"loc_a", "loc_a2"}
    assert manager.status_code == 200
    assert manager.json()["appointments"]["total"] == 3
    assert manager.json()["memberships"]["active_memberships"] == 1
    assert manager.json()["locations"] == [{"id": "loc_a", "name": "Winter Park"}]
    assert forbidden_location.status_code == 403


def test_insights_reject_unauthorized_roles_and_invalid_ranges(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    today = date.today()
    with TestClient(app) as client:
        unauthorized = client.get(
            "/api/v1/reports/insights",
            headers=development_headers(role="front_desk"),
        )
        reversed_range = client.get(
            "/api/v1/reports/insights",
            params={
                "start_date": today.isoformat(),
                "end_date": (today - timedelta(days=1)).isoformat(),
            },
            headers=development_headers(),
        )
        oversized_range = client.get(
            "/api/v1/reports/insights",
            params={
                "start_date": (today - timedelta(days=366)).isoformat(),
                "end_date": today.isoformat(),
            },
            headers=development_headers(),
        )

    assert unauthorized.status_code == 403
    assert reversed_range.status_code == 422
    assert reversed_range.json()["detail"] == "start_date must be on or before end_date"
    assert oversized_range.status_code == 422
    assert oversized_range.json()["detail"] == "Reporting ranges cannot exceed 366 days"
