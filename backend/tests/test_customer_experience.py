from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.auth import VerifiedIdentity
from app.database import TenantSession, bind_session_to_organization
from app.dependencies import get_identity
from app.main import app
from app.models import (
    Appointment,
    Client,
    ClientAccount,
    OrganizationMembership,
    OrganizationRole,
    UserAccount,
)


def development_headers(
    role: str = "owner",
    organization_id: str = "org_a",
    user: str | None = None,
) -> dict[str, str]:
    return {
        "X-Auvora-Dev-Organization": organization_id,
        "X-Auvora-Dev-Role": role,
        "X-Auvora-Dev-User": user or f"dev_{role}",
    }


def next_monday_at(hour: int) -> str:
    booking_date = date.today() + timedelta(days=(7 - date.today().weekday()) % 7 or 7)
    return datetime.combine(
        booking_date,
        time(hour, 0),
        tzinfo=ZoneInfo("America/New_York"),
    ).isoformat()


def public_booking_payload(
    *,
    email: str,
    starts_at: str,
    idempotency_key: str,
    form_submissions: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    return {
        "location_id": "loc_a",
        "service_id": "svc_a",
        "resource_id": "res_a",
        "starts_at": starts_at,
        "contact": {
            "first_name": "Public",
            "last_name": "Guest",
            "email": email,
            "phone": "555-0100",
            "date_of_birth": "1990-01-01",
        },
        "form_submissions": form_submissions or [],
        "notes": "Public booking test",
        "idempotency_key": idempotency_key,
    }


def create_required_form(client: TestClient, *, kind: str, name: str) -> dict[str, object]:
    response = client.post(
        "/api/v1/form-templates",
        headers=development_headers(),
        json={
            "location_id": None,
            "modality_id": None,
            "name": name,
            "kind": kind,
            "body": "Review before booking.",
            "questions": [
                {
                    "key": "accepted",
                    "label": "I confirm this statement",
                    "type": "boolean",
                    "required": True,
                }
            ],
            "requires_signature": True,
            "required_before_booking": True,
            "valid_for_days": 90,
        },
    )
    assert response.status_code == 201
    return response.json()


def public_form_submission(template_id: str, *, accepted: bool = True) -> dict[str, object]:
    return {
        "template_id": template_id,
        "responses": {"accepted": accepted},
        "signed_name": "Public Guest",
    }


def test_public_catalog_and_availability_are_active_and_tenant_safe(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        studio = client.get("/api/public/v1/unwind-chiropractic")
        other_studio = client.get("/api/public/v1/bayshore-pt")
        missing = client.get("/api/public/v1/not-a-studio")
        cross_tenant = client.get(
            "/api/public/v1/unwind-chiropractic/availability",
            params={"location_id": "loc_b", "service_id": "svc_b", "date": date.today()},
        )

    assert studio.status_code == 200, studio.text
    assert other_studio.status_code == 200
    assert missing.status_code == 404
    assert cross_tenant.status_code == 404
    assert [location["id"] for location in studio.json()["locations"]] == ["loc_a"]
    assert [location["id"] for location in other_studio.json()["locations"]] == ["loc_b"]
    assert len(studio.json()["locations"][0]["hours"]) == 7
    assert "active" not in studio.json()["locations"][0]
    assert "setup_buffer_minutes" not in studio.json()["services"][0]
    assert "organization_id" not in str(studio.json())


def test_public_booking_is_idempotent_and_resource_conflicts_do_not_duplicate(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    starts_at = next_monday_at(10)
    payload = public_booking_payload(
        email="new.guest@example.com",
        starts_at=starts_at,
        idempotency_key="public-booking-one",
    )
    conflict_payload = public_booking_payload(
        email="second.guest@example.com",
        starts_at=starts_at,
        idempotency_key="public-booking-two",
    )

    with TestClient(app) as client:
        first = client.post("/api/public/v1/unwind-chiropractic/bookings", json=payload)
        replay = client.post("/api/public/v1/unwind-chiropractic/bookings", json=payload)
        conflict = client.post("/api/public/v1/unwind-chiropractic/bookings", json=conflict_payload)

    assert first.status_code == 201
    assert replay.status_code == 201
    assert replay.json()["appointment"]["id"] == first.json()["appointment"]["id"]
    assert conflict.status_code == 409

    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        assert (
            database.scalar(
                select(func.count())
                .select_from(Client)
                .where(Client.email == "new.guest@example.com")
            )
            == 1
        )
        assert (
            database.scalar(
                select(func.count())
                .select_from(Appointment)
                .where(Appointment.booking_idempotency_key == "public-booking-one")
            )
            == 1
        )
        assert (
            database.scalar(
                select(func.count())
                .select_from(Appointment)
                .where(Appointment.booking_idempotency_key == "public-booking-two")
            )
            == 0
        )
        assert (
            database.scalar(
                select(func.count())
                .select_from(Client)
                .where(Client.email == "second.guest@example.com")
            )
            == 0
        )


def test_public_booking_enforces_forms_and_holds_review_required_intake(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        waiver = create_required_form(client, kind="liability_waiver", name="Public Waiver")
        missing_forms = client.post(
            "/api/public/v1/unwind-chiropractic/bookings",
            json=public_booking_payload(
                email="forms.guest@example.com",
                starts_at=next_monday_at(11),
                idempotency_key="public-missing-forms",
            ),
        )
        confirmed = client.post(
            "/api/public/v1/unwind-chiropractic/bookings",
            json=public_booking_payload(
                email="forms.guest@example.com",
                starts_at=next_monday_at(11),
                idempotency_key="public-valid-waiver",
                form_submissions=[public_form_submission(str(waiver["id"]))],
            ),
        )
        readiness = create_required_form(
            client,
            kind="safety_screening",
            name="Readiness Review",
        )
        held = client.post(
            "/api/public/v1/unwind-chiropractic/bookings",
            json=public_booking_payload(
                email="review.guest@example.com",
                starts_at=next_monday_at(13),
                idempotency_key="public-review-required",
                form_submissions=[
                    public_form_submission(str(waiver["id"])),
                    public_form_submission(str(readiness["id"])),
                ],
            ),
        )
        blocked = client.post(
            "/api/public/v1/unwind-chiropractic/bookings",
            json=public_booking_payload(
                email="blocked.guest@example.com",
                starts_at=next_monday_at(15),
                idempotency_key="public-blocked-intake",
                form_submissions=[
                    public_form_submission(str(waiver["id"]), accepted=False),
                    public_form_submission(str(readiness["id"])),
                ],
            ),
        )

    assert missing_forms.status_code == 422
    assert confirmed.status_code == 201
    assert confirmed.json()["outcome"] == "confirmed"
    assert confirmed.json()["appointment"]["status"] == "confirmed"
    assert held.status_code == 201
    assert held.json()["outcome"] == "pending_review"
    assert held.json()["appointment"]["status"] == "held"
    assert blocked.status_code == 422

    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        assert (
            database.scalar(
                select(func.count())
                .select_from(Appointment)
                .where(Appointment.booking_idempotency_key == "public-blocked-intake")
            )
            == 0
        )
        assert (
            database.scalar(
                select(func.count())
                .select_from(Client)
                .where(Client.email == "blocked.guest@example.com")
            )
            == 0
        )


def test_client_portal_is_bound_to_the_signed_in_client(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        client_record = database.get(Client, "client_a")
        assert client_record is not None
        client_record.email = "maya@example.invalid"
        database.commit()

    portal_headers = development_headers("client", user="maya")
    with TestClient(app) as client:
        profile = client.get("/api/v1/client-portal/profile", headers=portal_headers)
        appointments = client.get("/api/v1/client-portal/appointments", headers=portal_headers)
        staff_denied = client.get(
            "/api/v1/client-portal/profile", headers=development_headers("owner")
        )
        created = client.post(
            "/api/v1/client-portal/appointments",
            headers=portal_headers,
            json={
                "client_id": "client_b",
                "location_id": "loc_a",
                "service_id": "svc_a",
                "resource_id": "res_a",
                "starts_at": next_monday_at(14),
                "notes": "Client portal booking",
                "idempotency_key": "client-portal-booking",
            },
        )

    assert profile.status_code == 200
    assert profile.json()["id"] == "client_a"
    assert appointments.status_code == 200
    assert all(appointment["client_id"] == "client_a" for appointment in appointments.json())
    assert staff_denied.status_code == 403
    assert created.status_code == 201
    assert created.json()["client_id"] == "client_a"


def test_client_portal_commerce_and_invoices_are_client_scoped(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    portal_headers = development_headers("client", user="maya")
    owner_headers = development_headers()
    with TestClient(app) as client:
        purchased_offer = client.post(
            "/api/v1/package-offers",
            headers=owner_headers,
            json={
                "modality_id": "mod_a",
                "name": "Client Float Pack",
                "description": "Three float visits",
                "price_cents": 15000,
                "included_credits": 3,
                "valid_for_days": 90,
            },
        )
        unrelated_offer = client.post(
            "/api/v1/package-offers",
            headers=owner_headers,
            json={
                "modality_id": None,
                "name": "Unpurchased Pack",
                "description": "Not visible in this client's wallet",
                "price_cents": 5000,
                "included_credits": 1,
                "valid_for_days": 30,
            },
        )
        other_client = client.post(
            "/api/v1/clients",
            headers=owner_headers,
            json={
                "first_name": "Other",
                "last_name": "Client",
                "email": "other.client@example.com",
                "phone": "",
                "home_location_id": "loc_a",
                "notes": "",
            },
        )
        assert purchased_offer.status_code == 201
        assert unrelated_offer.status_code == 201
        assert other_client.status_code == 201

        own_invoice = client.post(
            "/api/v1/clients/client_a/invoices",
            headers=owner_headers,
            json={
                "location_id": "loc_a",
                "item_type": "package",
                "item_id": purchased_offer.json()["id"],
                "tax_cents": 0,
                "note": "Portal purchase",
                "idempotency_key": "portal-own-invoice",
            },
        )
        other_invoice = client.post(
            f"/api/v1/clients/{other_client.json()['id']}/invoices",
            headers=owner_headers,
            json={
                "location_id": "loc_a",
                "item_type": "package",
                "item_id": unrelated_offer.json()["id"],
                "tax_cents": 0,
                "note": "Another client's purchase",
                "idempotency_key": "portal-other-invoice",
            },
        )
        assert own_invoice.status_code == 201
        assert other_invoice.status_code == 201
        paid = client.post(
            f"/api/v1/invoices/{own_invoice.json()['id']}/payments",
            headers=owner_headers,
            json={"provider": "cash", "idempotency_key": "portal-own-payment"},
        )
        assert paid.status_code == 201

        commerce = client.get("/api/v1/client-portal/commerce", headers=portal_headers)
        invoices = client.get("/api/v1/client-portal/invoices", headers=portal_headers)

    assert commerce.status_code == 200
    assert [offer["id"] for offer in commerce.json()["package_offers"]] == [
        purchased_offer.json()["id"]
    ]
    assert len(commerce.json()["packages"]) == 1
    assert commerce.json()["balances"] == [{"modality_id": "mod_a", "balance": 3}]
    assert invoices.status_code == 200
    assert [invoice["id"] for invoice in invoices.json()] == [own_invoice.json()["id"]]
    assert invoices.json()[0]["status"] == "paid"


def test_authenticated_client_provisioning_is_idempotent_for_one_account_binding(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    identity = VerifiedIdentity(
        clerk_user_id="clerk_public_client",
        clerk_organization_id="org_a",
        role=OrganizationRole.CLIENT,
        email="maya@example.invalid",
        full_name="Maya Brooks",
    )

    async def verified_identity() -> VerifiedIdentity:
        return identity

    app.dependency_overrides[get_identity] = verified_identity
    try:
        with TestClient(app) as client:
            responses = [
                client.get("/api/v1/client-portal/profile"),
                client.get("/api/v1/client-portal/profile"),
            ]
    finally:
        app.dependency_overrides.pop(get_identity, None)

    assert [response.status_code for response in responses] == [200, 200], [
        response.text for response in responses
    ]
    assert {response.json()["id"] for response in responses} == {"client_a"}
    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        assert (
            database.scalar(
                select(func.count())
                .select_from(UserAccount)
                .where(UserAccount.clerk_user_id == "clerk_public_client")
            )
            == 1
        )
        assert database.scalar(select(func.count()).select_from(ClientAccount)) == 1


def _organizationless_identity(clerk_user_id: str, email: str) -> VerifiedIdentity:
    return VerifiedIdentity(
        clerk_user_id=clerk_user_id,
        clerk_organization_id="",
        role=OrganizationRole.CLIENT,
        email=email,
        full_name="Maya Brooks",
    )


def test_client_portal_signs_in_without_a_clerk_organization_via_studio_header(
    seeded_factory: sessionmaker[TenantSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def verify(token: str, settings: object = None) -> VerifiedIdentity:
        return _organizationless_identity("clerk_portal_client", "maya@example.invalid")

    monkeypatch.setattr("app.dependencies.verify_bearer_token", verify)
    with TestClient(app) as client:
        bearer = {"Authorization": "Bearer portal-token"}
        missing_studio = client.get("/api/v1/client-portal/profile", headers=bearer)
        profile = client.get(
            "/api/v1/client-portal/profile",
            headers={**bearer, "X-Auvora-Studio": "unwind-chiropractic"},
        )
        other_studio = client.get(
            "/api/v1/client-portal/profile",
            headers={**bearer, "X-Auvora-Studio": "bayshore-pt"},
        )

    assert missing_studio.status_code == 403
    assert profile.status_code == 200, profile.text
    assert profile.json()["id"] == "client_a"
    assert other_studio.status_code == 403


def test_client_portal_rejects_staff_signing_in_without_an_organization(
    seeded_factory: sessionmaker[TenantSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        database.add(
            UserAccount(
                id="user_portal_staff",
                clerk_user_id="clerk_portal_staff",
                email="maya@example.invalid",
                full_name="Staff With Client Email",
            )
        )
        database.flush()
        database.add(
            OrganizationMembership(
                id="membership_portal_staff",
                organization_id="org_a",
                user_id="user_portal_staff",
                role=OrganizationRole.OWNER,
            )
        )
        database.commit()

    async def verify(token: str, settings: object = None) -> VerifiedIdentity:
        return _organizationless_identity("clerk_portal_staff", "maya@example.invalid")

    monkeypatch.setattr("app.dependencies.verify_bearer_token", verify)
    with TestClient(app) as client:
        response = client.get(
            "/api/v1/client-portal/profile",
            headers={
                "Authorization": "Bearer staff-token",
                "X-Auvora-Studio": "unwind-chiropractic",
            },
        )
        staff_api = client.get(
            "/api/v1/clients",
            headers={
                "Authorization": "Bearer staff-token",
                "X-Auvora-Studio": "unwind-chiropractic",
            },
        )

    assert response.status_code == 403
    assert staff_api.status_code == 403


def test_client_portal_submits_an_outstanding_form(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        client_record = database.get(Client, "client_a")
        assert client_record is not None
        client_record.email = "maya@example.invalid"
        database.commit()

    portal_headers = development_headers("client", user="maya")
    with TestClient(app) as client:
        template = create_required_form(client, kind="liability_waiver", name="Portal Waiver")
        submitted = client.post(
            "/api/v1/client-portal/forms",
            headers=portal_headers,
            json=public_form_submission(str(template["id"])),
        )
        forms = client.get("/api/v1/client-portal/forms", headers=portal_headers)

    assert submitted.status_code == 201, submitted.text
    assert submitted.json()["template_id"] == template["id"]
    assert template["id"] in {
        submission["template_id"] for submission in forms.json()["submissions"]
    }
