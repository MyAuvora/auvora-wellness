from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app import billing
from app.config import get_settings
from app.database import TenantSession, bind_session_to_organization
from app.main import app
from app.models import Invoice, Payment

APPROVED_CARD = {"number": "4242 4242 4242 4242", "exp_month": 12, "exp_year": 2099, "cvc": "123"}
DECLINED_CARD = {**APPROVED_CARD, "number": "4000 0000 0000 0002"}


def development_headers(
    role: str = "owner", organization_id: str = "org_a", user: str | None = None
) -> dict[str, str]:
    return {
        "X-Auvora-Dev-Organization": organization_id,
        "X-Auvora-Dev-Role": role,
        "X-Auvora-Dev-User": user or f"dev_{role}",
    }


PORTAL_HEADERS = development_headers("client", user="maya")


@pytest.fixture
def demo_cards(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings().model_copy(update={"card_payments_mode": "demo"})
    monkeypatch.setattr(billing, "get_settings", lambda: settings)


def create_package(client: TestClient, name: str = "Demo Float Pack") -> str:
    response = client.post(
        "/api/v1/package-offers",
        headers=development_headers(),
        json={
            "modality_id": "mod_a",
            "name": name,
            "description": "Three float visits",
            "price_cents": 15000,
            "included_credits": 3,
            "valid_for_days": 90,
        },
    )
    assert response.status_code == 201
    return str(response.json()["id"])


def create_invoice(client: TestClient, offer_id: str, key: str = "demo-invoice") -> str:
    response = client.post(
        "/api/v1/clients/client_a/invoices",
        headers=development_headers(),
        json={
            "location_id": "loc_a",
            "item_type": "package",
            "item_id": offer_id,
            "tax_cents": 0,
            "note": "",
            "idempotency_key": key,
        },
    )
    assert response.status_code == 201
    return str(response.json()["id"])


def card_payment(client: TestClient, invoice_id: str, key: str, card: object) -> object:
    return client.post(
        f"/api/v1/invoices/{invoice_id}/payments",
        headers=development_headers("owner"),
        json={"provider": "stripe", "idempotency_key": key, "demo_card": card},
    )


def test_staff_demo_card_payment_succeeds_declines_and_refunds(
    seeded_factory: sessionmaker[TenantSession], demo_cards: None
) -> None:
    with TestClient(app) as client:
        settings = client.get("/api/v1/settings/payments", headers=development_headers())
        precheck_ok = client.post(
            "/api/v1/payments/demo-card/check",
            headers=development_headers("front_desk"),
            json=APPROVED_CARD,
        )
        precheck_declined = client.post(
            "/api/v1/payments/demo-card/check",
            headers=development_headers("front_desk"),
            json=DECLINED_CARD,
        )
        invoice_id = create_invoice(client, create_package(client))
        declined = card_payment(client, invoice_id, "declined", DECLINED_CARD)
        invalid = card_payment(client, invoice_id, "invalid", {**APPROVED_CARD, "number": "1234"})
        expired = card_payment(client, invoice_id, "expired", {**APPROVED_CARD, "exp_year": 2001})
        missing = card_payment(client, invoice_id, "missing", None)
        paid = card_payment(client, invoice_id, "approved", APPROVED_CARD)
        retried = card_payment(client, invoice_id, "approved", APPROVED_CARD)
        payment_id = paid.json()["payments"][0]["id"]
        synced = client.post(
            f"/api/v1/payments/{payment_id}/sync", headers=development_headers("owner")
        )
        refunded = client.post(
            f"/api/v1/payments/{payment_id}/refunds",
            headers=development_headers("owner"),
            json={"amount_cents": 15000, "reason": "Demo refund", "idempotency_key": "r1"},
        )

    assert settings.json()["demo_mode"] is True
    assert precheck_ok.status_code == 204
    assert precheck_declined.status_code == 402
    assert declined.status_code == 402
    assert invalid.status_code == 422
    assert expired.status_code == 422
    assert missing.status_code == 422
    assert paid.status_code == 201
    assert paid.json()["status"] == "paid"
    assert paid.json()["payments"][0]["provider"] == "stripe"
    assert paid.json()["payments"][0]["provider_payment_id"].startswith("demo_card_")
    assert retried.json()["payments"][0]["id"] == payment_id
    assert synced.status_code == 200
    assert refunded.status_code == 201
    assert refunded.json()["status"] == "refunded"
    assert refunded.json()["refunds"][0]["provider_refund_id"].startswith("demo_refund_")
    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        assert database.execute(select(func.count(Payment.id))).scalar_one() == 1


def test_card_payments_stay_on_stripe_outside_demo_mode(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        settings = client.get("/api/v1/settings/payments", headers=development_headers())
        invoice_id = create_invoice(client, create_package(client))
        attempted = card_payment(client, invoice_id, "stripe", APPROVED_CARD)
        catalog = client.get("/api/v1/client-portal/catalog", headers=PORTAL_HEADERS)
        purchase = client.post(
            "/api/v1/client-portal/purchases",
            headers=PORTAL_HEADERS,
            json={
                "location_id": "loc_a",
                "item_type": "package",
                "item_id": "missing",
                "idempotency_key": "k",
                "card": APPROVED_CARD,
            },
        )

    assert settings.json()["demo_mode"] is False
    assert attempted.status_code == 503
    assert catalog.json()["card_payments"] == "unavailable"
    assert purchase.status_code == 409


def test_client_portal_buys_packages_and_pays_own_invoices_with_demo_card(
    seeded_factory: sessionmaker[TenantSession], demo_cards: None
) -> None:
    with TestClient(app) as client:
        offer_id = create_package(client)
        catalog = client.get("/api/v1/client-portal/catalog", headers=PORTAL_HEADERS)
        purchase_body = {
            "location_id": "loc_a",
            "item_type": "package",
            "item_id": offer_id,
            "idempotency_key": "portal-buy-1",
            "card": APPROVED_CARD,
        }
        declined = client.post(
            "/api/v1/client-portal/purchases",
            headers=PORTAL_HEADERS,
            json={**purchase_body, "idempotency_key": "portal-decline", "card": DECLINED_CARD},
        )
        purchased = client.post(
            "/api/v1/client-portal/purchases", headers=PORTAL_HEADERS, json=purchase_body
        )
        repeated = client.post(
            "/api/v1/client-portal/purchases", headers=PORTAL_HEADERS, json=purchase_body
        )
        commerce = client.get("/api/v1/client-portal/commerce", headers=PORTAL_HEADERS)

        open_invoice = create_invoice(client, offer_id, key="staff-invoice")
        other = client.post(
            "/api/v1/clients",
            headers=development_headers(),
            json={
                "first_name": "Other",
                "last_name": "Client",
                "email": "other.demo@example.com",
                "phone": "",
                "home_location_id": "loc_a",
                "notes": "",
            },
        )
        other_invoice = client.post(
            f"/api/v1/clients/{other.json()['id']}/invoices",
            headers=development_headers(),
            json={
                "location_id": "loc_a",
                "item_type": "package",
                "item_id": offer_id,
                "tax_cents": 0,
                "note": "",
                "idempotency_key": "other-invoice",
            },
        )
        foreign = client.post(
            f"/api/v1/client-portal/invoices/{other_invoice.json()['id']}/payments",
            headers=PORTAL_HEADERS,
            json={"idempotency_key": "pay-foreign", "card": APPROVED_CARD},
        )
        paid_open = client.post(
            f"/api/v1/client-portal/invoices/{open_invoice}/payments",
            headers=PORTAL_HEADERS,
            json={"idempotency_key": "pay-open", "card": APPROVED_CARD},
        )

    assert catalog.status_code == 200
    assert catalog.json()["card_payments"] == "demo"
    assert offer_id in [offer["id"] for offer in catalog.json()["package_offers"]]
    assert declined.status_code == 402
    assert purchased.status_code == 201
    assert purchased.json()["status"] == "paid"
    assert repeated.json()["id"] == purchased.json()["id"]
    assert commerce.json()["balances"] == [{"modality_id": "mod_a", "balance": 3}]
    assert foreign.status_code == 404
    assert paid_open.status_code == 201
    assert paid_open.json()["status"] == "paid"
    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        assert database.execute(select(func.count(Invoice.id))).scalar_one() == 3
        assert database.execute(select(func.count(Payment.id))).scalar_one() == 2
