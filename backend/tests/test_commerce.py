from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.database import TenantSession, bind_session_to_organization
from app.main import app
from app.models import AuditEvent, CreditLedgerEntry


def development_headers(role: str = "owner", organization_id: str = "org_a") -> dict[str, str]:
    return {
        "X-Auvora-Dev-Organization": organization_id,
        "X-Auvora-Dev-Role": role,
        "X-Auvora-Dev-User": f"dev_{role}",
    }


def create_plan(client: TestClient, *, modality_id: str | None = "mod_a") -> dict[str, object]:
    response = client.post(
        "/api/v1/membership-plans",
        headers=development_headers(),
        json={
            "modality_id": modality_id,
            "name": "Float Monthly",
            "description": "Two float credits each month",
            "price_cents": 9900,
            "billing_interval": "monthly",
            "included_credits": 2,
        },
    )
    assert response.status_code == 201
    return response.json()


def create_package(client: TestClient) -> dict[str, object]:
    response = client.post(
        "/api/v1/package-offers",
        headers=development_headers(),
        json={
            "modality_id": None,
            "name": "Recovery Five Pack",
            "description": "Five universal recovery visits",
            "price_cents": 29900,
            "included_credits": 5,
            "valid_for_days": 180,
        },
    )
    assert response.status_code == 201
    return response.json()


def test_membership_enrollment_grants_ledger_backed_credits(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        plan = create_plan(client)
        enrollment = client.post(
            "/api/v1/clients/client_a/memberships",
            headers=development_headers("front_desk"),
            json={"plan_id": plan["id"], "starts_on": "2026-09-10"},
        )
        duplicate = client.post(
            "/api/v1/clients/client_a/memberships",
            headers=development_headers("front_desk"),
            json={"plan_id": plan["id"], "starts_on": "2026-09-10"},
        )

    assert enrollment.status_code == 201
    commerce = enrollment.json()
    assert commerce["memberships"][0]["status"] == "active"
    assert commerce["balances"] == [{"modality_id": "mod_a", "balance": 2}]
    assert commerce["credit_entries"][0]["entry_type"] == "membership_grant"
    assert duplicate.status_code == 409


def test_package_and_adjustment_preserve_balance_invariants(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        offer = create_package(client)
        issued = client.post(
            "/api/v1/clients/client_a/packages",
            headers=development_headers("front_desk"),
            json={
                "package_offer_id": offer["id"],
                "note": "Paid outside Auvora",
                "reference_key": "package-sale-1001",
            },
        )
        duplicate_package = client.post(
            "/api/v1/clients/client_a/packages",
            headers=development_headers("front_desk"),
            json={
                "package_offer_id": offer["id"],
                "note": "Retried request",
                "reference_key": "package-sale-1001",
            },
        )
        adjusted = client.post(
            "/api/v1/clients/client_a/credit-adjustments",
            headers=development_headers("manager"),
            json={
                "amount": -2,
                "modality_id": None,
                "reason": "Correct duplicate visit credits",
                "reference_key": "support-1001",
            },
        )
        duplicate_reference = client.post(
            "/api/v1/clients/client_a/credit-adjustments",
            headers=development_headers("manager"),
            json={
                "amount": 1,
                "modality_id": None,
                "reason": "Retry should not duplicate",
                "reference_key": "support-1001",
            },
        )
        negative = client.post(
            "/api/v1/clients/client_a/credit-adjustments",
            headers=development_headers("manager"),
            json={
                "amount": -4,
                "modality_id": None,
                "reason": "Would overdraw wallet",
                "reference_key": "support-1002",
            },
        )

    assert issued.status_code == 201
    assert issued.json()["balances"] == [{"modality_id": None, "balance": 5}]
    assert duplicate_package.status_code == 409
    assert adjusted.status_code == 201
    assert adjusted.json()["balances"] == [{"modality_id": None, "balance": 3}]
    assert duplicate_reference.status_code == 409
    assert negative.status_code == 409


def test_catalog_and_client_commerce_are_tenant_isolated(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        create_plan(client)
        hidden_catalog = client.get(
            "/api/v1/commerce/catalog", headers=development_headers(organization_id="org_b")
        )
        inactive_for_front_desk = client.get(
            "/api/v1/commerce/catalog?include_inactive=true",
            headers=development_headers("front_desk"),
        )
        cross_tenant_modality = client.post(
            "/api/v1/package-offers",
            headers=development_headers(),
            json={
                "modality_id": "mod_b",
                "name": "Invalid Cross Tenant Package",
                "price_cents": 1000,
                "included_credits": 1,
                "valid_for_days": 30,
            },
        )
        hidden_client = client.get(
            "/api/v1/clients/client_a/commerce",
            headers=development_headers(organization_id="org_b"),
        )

    assert hidden_catalog.status_code == 200
    assert hidden_catalog.json() == {
        "membership_plans": [],
        "package_offers": [],
        "product_offers": [],
    }
    assert inactive_for_front_desk.status_code == 403
    assert cross_tenant_modality.status_code == 404
    assert hidden_client.status_code == 404


def test_commerce_permissions_and_status_audit(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        plan = create_plan(client)
        front_desk_plan = client.post(
            "/api/v1/membership-plans",
            headers=development_headers("front_desk"),
            json={
                "name": "Unauthorized",
                "price_cents": 1000,
                "billing_interval": "monthly",
                "included_credits": 1,
            },
        )
        enrollment = client.post(
            "/api/v1/clients/client_a/memberships",
            headers=development_headers("front_desk"),
            json={"plan_id": plan["id"], "starts_on": "2026-09-10"},
        )
        membership_id = enrollment.json()["memberships"][0]["id"]
        paused = client.patch(
            f"/api/v1/client-memberships/{membership_id}",
            headers=development_headers("front_desk"),
            json={"status": "paused", "reason": "Client requested a travel pause"},
        )
        specialist_read = client.get(
            "/api/v1/clients/client_a/commerce", headers=development_headers("specialist")
        )
        front_desk_adjustment = client.post(
            "/api/v1/clients/client_a/credit-adjustments",
            headers=development_headers("front_desk"),
            json={
                "amount": 1,
                "reason": "Unauthorized adjustment",
                "reference_key": "front-desk-adjustment",
            },
        )
        client_read = client.get(
            "/api/v1/clients/client_a/commerce", headers=development_headers("client")
        )

    assert front_desk_plan.status_code == 403
    assert enrollment.status_code == 201
    assert paused.status_code == 200
    assert paused.json()["memberships"][0]["status"] == "paused"
    assert specialist_read.status_code == 200
    assert front_desk_adjustment.status_code == 403
    assert client_read.status_code == 403

    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        actions = set(database.execute(select(AuditEvent.action)).scalars())
        entries = list(database.execute(select(CreditLedgerEntry)).scalars())
    assert "membership_plan.create" in actions
    assert "client_membership.create" in actions
    assert "client_membership.status_update" in actions
    assert len(entries) == 1
