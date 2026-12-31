from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.database import TenantSession, bind_session_to_organization
from app.main import app
from app.models import (
    Appointment,
    AppointmentStatus,
    Invoice,
    InvoiceStatus,
    OrganizationMembership,
    OrganizationRole,
    Payment,
    PaymentProvider,
    PaymentStatus,
    Refund,
    RefundStatus,
    UserAccount,
)
from app.staff_pay import build_report
from tests.test_commerce import development_headers


def seed_specialist(factory: sessionmaker[TenantSession]) -> str:
    now = datetime.now(timezone.utc).replace(hour=15, minute=0, second=0, microsecond=0)
    with factory() as database:
        bind_session_to_organization(database, "org_a")
        database.add(
            UserAccount(
                id="user_sam",
                clerk_user_id="clerk_sam",
                email="sam@example.com",
                full_name="Sam Rivera",
            )
        )
        database.flush()
        database.add(
            OrganizationMembership(
                id="mem_sam",
                organization_id="org_a",
                user_id="user_sam",
                role=OrganizationRole.SPECIALIST,
            )
        )
        for index, (minutes, state) in enumerate(
            (
                (60, AppointmentStatus.COMPLETED),
                (30, AppointmentStatus.COMPLETED),
                (60, AppointmentStatus.NO_SHOW),
            )
        ):
            starts = now - timedelta(hours=index + 1)
            database.add(
                Appointment(
                    id=f"appt_sam_{index}",
                    organization_id="org_a",
                    location_id="loc_a",
                    client_id="client_a",
                    service_id="svc_a",
                    status=state,
                    starts_at=starts,
                    ends_at=starts + timedelta(minutes=minutes),
                    staff_user_id="user_sam",
                )
            )
        database.add(
            Invoice(
                id="inv_sam",
                organization_id="org_a",
                number="INV-SAM",
                client_id="client_a",
                location_id="loc_a",
                status=InvoiceStatus.PARTIALLY_REFUNDED,
                subtotal_cents=20_000,
                total_cents=20_000,
                amount_paid_cents=20_000,
                amount_refunded_cents=5_000,
                idempotency_key="inv_sam",
                created_by_user_id="user_sam",
            )
        )
        database.flush()
        database.add(
            Payment(
                id="pay_sam",
                organization_id="org_a",
                invoice_id="inv_sam",
                provider=PaymentProvider.CASH,
                status=PaymentStatus.SUCCEEDED,
                amount_cents=20_000,
                idempotency_key="pay_sam",
                processed_at=now,
            )
        )
        database.flush()
        database.add(
            Refund(
                id="refund_sam",
                organization_id="org_a",
                invoice_id="inv_sam",
                payment_id="pay_sam",
                status=RefundStatus.SUCCEEDED,
                amount_cents=5_000,
                idempotency_key="refund_sam",
                reason="Returned product",
                processed_at=now,
            )
        )
        database.commit()
    return now.date().isoformat()


def test_pay_report_uses_rates_sessions_and_sales(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    today = seed_specialist(seeded_factory)
    with TestClient(app) as client:
        saved = client.put(
            "/api/v1/staff-pay/rates/user_sam",
            headers=development_headers(),
            json={"hourly_rate_cents": 3000, "session_rate_cents": 1000, "commission_percent": 10},
        )
        assert saved.status_code == 204
        report = client.get(
            f"/api/v1/staff-pay?start_date={today}&end_date={today}",
            headers=development_headers(),
        )
        assert report.status_code == 200
        [sam] = [row for row in report.json()["staff"] if row["user_id"] == "user_sam"]
        assert sam["sessions"] == 2
        assert sam["hours"] == 1.5
        assert sam["sales_cents"] == 15_000
        assert sam["hourly_pay_cents"] == 4_500
        assert sam["session_pay_cents"] == 2_000
        assert sam["commission_cents"] == 1_500
        assert sam["total_pay_cents"] == 8_000

        partial = client.put(
            "/api/v1/staff-pay/rates/user_sam",
            headers=development_headers(),
            json={"commission_percent": 0},
        )
        assert partial.status_code == 204
        [sam] = [
            row
            for row in client.get("/api/v1/staff-pay", headers=development_headers()).json()[
                "staff"
            ]
            if row["user_id"] == "user_sam"
        ]
        assert sam["hourly_rate_cents"] == 3000
        assert sam["commission_cents"] == 0


def test_pay_is_limited_to_owners_managers_and_own_studio(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    seed_specialist(seeded_factory)
    with TestClient(app) as client:
        assert (
            client.get("/api/v1/staff-pay", headers=development_headers("front_desk")).status_code
            == 403
        )
        assert (
            client.get("/api/v1/staff-pay", headers=development_headers("specialist")).status_code
            == 403
        )
        assert (
            client.put(
                "/api/v1/staff-pay/rates/user_sam",
                headers=development_headers("front_desk"),
                json={"hourly_rate_cents": 1},
            ).status_code
            == 403
        )
        assert (
            client.put(
                "/api/v1/staff-pay/rates/user_sam",
                headers=development_headers(organization_id="org_b"),
                json={"hourly_rate_cents": 1},
            ).status_code
            == 404
        )
        other = client.get(
            "/api/v1/staff-pay", headers=development_headers(organization_id="org_b")
        )
        assert all(row["user_id"] != "user_sam" for row in other.json()["staff"])
        assert (
            client.get(
                "/api/v1/staff-pay?start_date=2026-02-01&end_date=2026-01-01",
                headers=development_headers(),
            ).status_code
            == 422
        )


def test_owners_are_listed_and_only_owners_change_owner_pay(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    seed_specialist(seeded_factory)
    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        database.add(
            UserAccount(id="user_boss", clerk_user_id="clerk_boss", email="boss@example.com")
        )
        database.flush()
        database.add(
            OrganizationMembership(
                id="mem_boss",
                organization_id="org_a",
                user_id="user_boss",
                role=OrganizationRole.OWNER,
            )
        )
        database.commit()
    with TestClient(app) as client:
        rows = client.get("/api/v1/staff-pay", headers=development_headers()).json()["staff"]
        assert "user_boss" in {row["user_id"] for row in rows}
        refused = client.put(
            "/api/v1/staff-pay/rates/user_boss",
            headers=development_headers("manager"),
            json={"hourly_rate_cents": 9000},
        )
        allowed = client.put(
            "/api/v1/staff-pay/rates/user_boss",
            headers=development_headers(),
            json={"hourly_rate_cents": 9000},
        )
    assert refused.status_code == 403
    assert allowed.status_code == 204


def test_location_limited_report_skips_other_locations(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    today = date.fromisoformat(seed_specialist(seeded_factory))
    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        everywhere = build_report(database, today, today)
        elsewhere = build_report(database, today, today, ("loc_elsewhere",))
    [sam] = [row for row in everywhere.staff if row.user_id == "user_sam"]
    assert sam.sessions == 2 and sam.sales_cents == 15_000
    [sam] = [row for row in elsewhere.staff if row.user_id == "user_sam"]
    assert sam.sessions == 0 and sam.sales_cents == 0


def test_scoped_reports_say_so_and_mark_owner_rows_read_only(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    today = date.fromisoformat(seed_specialist(seeded_factory))
    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        full = build_report(database, today, today)
        scoped = build_report(database, today, today, ("loc_a",), OrganizationRole.MANAGER)
    assert "assigned locations" not in full.note
    assert "assigned locations" in scoped.note
    assert all(row.can_edit_rate for row in full.staff)
    assert all(row.can_edit_rate == (row.role != OrganizationRole.OWNER) for row in scoped.staff)


def test_dashboard_names_who_runs_upcoming_sessions(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    seed_specialist(seeded_factory)
    starts = datetime.now(timezone.utc) + timedelta(hours=2)
    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        database.add(
            Appointment(
                id="appt_sam_next",
                organization_id="org_a",
                location_id="loc_a",
                client_id="client_a",
                service_id="svc_a",
                status=AppointmentStatus.CONFIRMED,
                starts_at=starts,
                ends_at=starts + timedelta(minutes=60),
                staff_user_id="user_sam",
            )
        )
        database.commit()
    with TestClient(app) as client:
        body = client.get("/api/v1/dashboard", headers=development_headers()).json()
    assert "appt_sam_next" in [item["id"] for item in body["upcoming"]]
    assert body["staff_names"] == {"user_sam": "Sam Rivera"}
