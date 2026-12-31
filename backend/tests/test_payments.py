from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app import api, payments
from app.authorization import Permission, role_has_permission
from app.config import Settings
from app.database import TenantSession, bind_session_to_organization
from app.main import app
from app.models import (
    ClientMembership,
    ClientPackage,
    CreditLedgerEntry,
    FinancialEvent,
    Invoice,
    InvoiceStatus,
    Organization,
    OrganizationRole,
    PackageOffer,
    Payment,
    Refund,
)
from app.payments import StripeGateway, StripePaymentIntent, StripeRefundResult


def development_headers(role: str = "owner", organization_id: str = "org_a") -> dict[str, str]:
    return {
        "X-Auvora-Dev-Organization": organization_id,
        "X-Auvora-Dev-Role": role,
        "X-Auvora-Dev-User": f"dev_{role}",
    }


def create_package(client: TestClient, *, name: str = "Recovery Five Pack") -> dict[str, object]:
    response = client.post(
        "/api/v1/package-offers",
        headers=development_headers(),
        json={
            "modality_id": "mod_a",
            "name": name,
            "description": "Five float visits",
            "price_cents": 29900,
            "included_credits": 5,
            "valid_for_days": 180,
        },
    )
    assert response.status_code == 201
    return response.json()


def create_invoice(
    client: TestClient,
    item_id: str,
    *,
    item_type: str = "package",
    idempotency_key: str = "invoice-1001",
) -> dict[str, object]:
    response = client.post(
        "/api/v1/clients/client_a/invoices",
        headers=development_headers("owner"),
        json={
            "location_id": "loc_a",
            "item_type": item_type,
            "item_id": item_id,
            "tax_cents": 2100,
            "note": "Front desk sale",
            "idempotency_key": idempotency_key,
        },
    )
    assert response.status_code == 201
    return response.json()


def test_cash_payment_fulfills_exactly_once_after_success(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        package = create_package(client)
        invoice = create_invoice(client, str(package["id"]))
        with seeded_factory() as database:
            bind_session_to_organization(database, "org_a")
            offer = database.get(PackageOffer, str(package["id"]))
            assert offer is not None
            offer.name = "Changed after invoicing"
            offer.included_credits = 50
            offer.valid_for_days = 1
            database.commit()
        before_payment = client.get(
            "/api/v1/clients/client_a/commerce",
            headers=development_headers("specialist"),
        )
        paid = client.post(
            f"/api/v1/invoices/{invoice['id']}/payments",
            headers=development_headers("owner"),
            json={"provider": "cash", "idempotency_key": "payment-1001"},
        )
        retried = client.post(
            f"/api/v1/invoices/{invoice['id']}/payments",
            headers=development_headers("owner"),
            json={"provider": "cash", "idempotency_key": "payment-1001"},
        )
        commerce = client.get(
            "/api/v1/clients/client_a/commerce",
            headers=development_headers("specialist"),
        )

    assert invoice["status"] == "open"
    assert invoice["total_cents"] == 32000
    assert invoice["lines"][0]["description"] == "Recovery Five Pack"
    assert invoice["lines"][0]["included_credits"] == 5
    assert invoice["lines"][0]["valid_for_days"] == 180
    assert before_payment.json()["packages"] == []
    assert before_payment.json()["balances"] == []
    assert paid.status_code == 201
    assert retried.status_code == 201
    assert retried.json()["id"] == paid.json()["id"]
    assert paid.json()["status"] == "paid"
    assert paid.json()["amount_paid_cents"] == 32000
    assert paid.json()["payments"][0]["status"] == "succeeded"
    assert commerce.json()["balances"] == [{"modality_id": "mod_a", "balance": 5}]

    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        client_package = database.execute(select(ClientPackage)).scalar_one()
        assert client_package.credits_granted == 5
        assert (client_package.expires_at - client_package.issued_at).days == 180
        assert database.execute(select(func.count(CreditLedgerEntry.id))).scalar_one() == 1
        assert database.execute(select(func.count(Payment.id))).scalar_one() == 1
        event_types = set(database.execute(select(FinancialEvent.event_type)).scalars())
    assert {
        "invoice.created",
        "payment.created",
        "payment.succeeded",
        "invoice.paid",
    } <= event_types


def test_invoice_and_payment_idempotency_keys_reject_different_requests(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        first_package = create_package(client, name="First Pack")
        second_package = create_package(client, name="Second Pack")
        invoice = create_invoice(client, str(first_package["id"]))
        reused_invoice_key = client.post(
            "/api/v1/clients/client_a/invoices",
            headers=development_headers("owner"),
            json={
                "location_id": "loc_a",
                "item_type": "package",
                "item_id": second_package["id"],
                "tax_cents": 2100,
                "note": "Front desk sale",
                "idempotency_key": "invoice-1001",
            },
        )
        first_payment = client.post(
            f"/api/v1/invoices/{invoice['id']}/payments",
            headers=development_headers("owner"),
            json={
                "provider": "external",
                "external_reference": "terminal-1001",
                "idempotency_key": "payment-shared",
            },
        )
        other_invoice = create_invoice(
            client, str(second_package["id"]), idempotency_key="invoice-1002"
        )
        reused_payment_key = client.post(
            f"/api/v1/invoices/{other_invoice['id']}/payments",
            headers=development_headers("owner"),
            json={"provider": "cash", "idempotency_key": "payment-shared"},
        )

    assert reused_invoice_key.status_code == 409
    assert first_payment.status_code == 201
    assert reused_payment_key.status_code == 409


def test_refund_permissions_and_credit_reversal(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        package = create_package(client)
        invoice = create_invoice(client, str(package["id"]))
        paid = client.post(
            f"/api/v1/invoices/{invoice['id']}/payments",
            headers=development_headers("owner"),
            json={"provider": "cash", "idempotency_key": "refund-payment"},
        ).json()
        payment_id = paid["payments"][0]["id"]
        forbidden = client.post(
            f"/api/v1/payments/{payment_id}/refunds",
            headers=development_headers("front_desk"),
            json={
                "amount_cents": 32000,
                "reason": "Client changed plans",
                "idempotency_key": "refund-1001",
            },
        )
        refunded = client.post(
            f"/api/v1/payments/{payment_id}/refunds",
            headers=development_headers("owner"),
            json={
                "amount_cents": 32000,
                "reason": "Client changed plans",
                "idempotency_key": "refund-1001",
            },
        )
        retried = client.post(
            f"/api/v1/payments/{payment_id}/refunds",
            headers=development_headers("owner"),
            json={
                "amount_cents": 32000,
                "reason": "Client changed plans",
                "idempotency_key": "refund-1001",
            },
        )
        commerce = client.get(
            "/api/v1/clients/client_a/commerce", headers=development_headers("specialist")
        )
        unassigned_location_history = client.get(
            "/api/v1/clients/client_a/invoices",
            headers=development_headers("specialist"),
        )
        hidden = client.get(
            "/api/v1/clients/client_a/invoices",
            headers=development_headers("specialist", organization_id="org_b"),
        )

    assert forbidden.status_code == 403
    assert role_has_permission(OrganizationRole.MANAGER, Permission.PAYMENT_REFUND)
    assert not role_has_permission(OrganizationRole.FRONT_DESK, Permission.PAYMENT_REFUND)
    assert refunded.status_code == 201
    assert retried.status_code == 201
    assert refunded.json()["status"] == "refunded"
    assert refunded.json()["amount_refunded_cents"] == 32000
    assert refunded.json()["refunds"][0]["status"] == "succeeded"
    assert commerce.json()["balances"] == [{"modality_id": "mod_a", "balance": 0}]
    assert unassigned_location_history.status_code == 200
    assert unassigned_location_history.json() == []
    assert hidden.status_code == 404

    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        entries = list(database.execute(select(CreditLedgerEntry)).scalars())
        assert [entry.amount for entry in entries] == [5, -5]
        assert database.execute(select(func.count(Refund.id))).scalar_one() == 1


def test_refund_rejects_consumed_credits(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        package = create_package(client)
        invoice = create_invoice(client, str(package["id"]))
        paid = client.post(
            f"/api/v1/invoices/{invoice['id']}/payments",
            headers=development_headers("owner"),
            json={"provider": "cash", "idempotency_key": "consumed-payment"},
        ).json()
        payment_id = paid["payments"][0]["id"]
        adjustment = client.post(
            "/api/v1/clients/client_a/credit-adjustments",
            headers=development_headers("manager"),
            json={
                "amount": -1,
                "modality_id": "mod_a",
                "reason": "Visit redeemed",
                "reference_key": "visit-1001",
            },
        )
        refund = client.post(
            f"/api/v1/payments/{payment_id}/refunds",
            headers=development_headers("owner"),
            json={
                "amount_cents": 32000,
                "reason": "Cannot reverse used visit",
                "idempotency_key": "refund-consumed",
            },
        )

    assert adjustment.status_code == 201
    assert refund.status_code == 409
    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        assert database.execute(select(func.count(Refund.id))).scalar_one() == 0


def stripe_signature(payload: bytes, secret: str = "whsec_test") -> str:
    timestamp = int(time.time())
    signature = hmac.new(
        secret.encode(), f"{timestamp}.".encode() + payload, hashlib.sha256
    ).hexdigest()
    return f"t={timestamp},v1={signature}"


@pytest.fixture(autouse=True)
def connected_stripe_account(request: pytest.FixtureRequest) -> None:
    if "seeded_factory" not in request.fixturenames:
        return
    factory = request.getfixturevalue("seeded_factory")
    with factory() as session:
        organization = session.get(Organization, "org_a")
        organization.stripe_account_id = "acct_test"
        organization.stripe_charges_enabled = True
        session.commit()


class FakeStripeGateway(StripeGateway):
    def __init__(self) -> None:
        super().__init__(
            Settings(
                stripe_secret_key="sk_test_fake",
                stripe_webhook_secret="whsec_test",
                stripe_api_base="https://stripe.invalid",
            )
        )
        self.amount_cents = 0
        self.currency = "usd"

    def create_customer(
        self,
        *,
        name: str,
        email: str,
        organization_id: str,
        client_id: str,
        idempotency_key: str,
        stripe_account: str | None = None,
    ) -> str:
        return "cus_test"

    def create_payment_intent(
        self,
        *,
        customer_id: str,
        amount_cents: int,
        currency: str,
        organization_id: str,
        invoice_id: str,
        payment_id: str,
        idempotency_key: str,
        stripe_account: str | None = None,
    ) -> StripePaymentIntent:
        self.amount_cents = amount_cents
        self.currency = currency
        return StripePaymentIntent(
            "pi_test",
            "pi_test_secret",
            "requires_payment_method",
            amount_cents,
            0,
            currency,
        )

    def retrieve_payment_intent(
        self, payment_intent_id: str, stripe_account: str | None = None
    ) -> StripePaymentIntent:
        return StripePaymentIntent(
            payment_intent_id,
            "pi_test_secret",
            "requires_payment_method",
            self.amount_cents,
            0,
            self.currency,
        )

    def create_refund(
        self,
        *,
        provider_payment_id: str,
        amount_cents: int,
        organization_id: str,
        invoice_id: str,
        refund_id: str,
        idempotency_key: str,
        stripe_account: str | None = None,
    ) -> StripeRefundResult:
        return StripeRefundResult("re_test", "pending", amount_cents, self.currency)


def test_stripe_webhook_fulfills_once_and_rejects_invalid_signatures(
    seeded_factory: sessionmaker[TenantSession], monkeypatch
) -> None:
    gateway = FakeStripeGateway()
    monkeypatch.setattr(api, "get_stripe_gateway", lambda: gateway)
    with TestClient(app) as client:
        package = create_package(client)
        invoice = create_invoice(client, str(package["id"]))
        pending = client.post(
            f"/api/v1/invoices/{invoice['id']}/payments",
            headers=development_headers("owner"),
            json={"provider": "stripe", "idempotency_key": "stripe-payment"},
        )
        payment_id = pending.json()["payments"][0]["id"]
        competing_payment = client.post(
            f"/api/v1/invoices/{invoice['id']}/payments",
            headers=development_headers("owner"),
            json={"provider": "cash", "idempotency_key": "competing-payment"},
        )
        event = {
            "id": "evt_payment_succeeded",
            "type": "payment_intent.succeeded",
            "data": {
                "object": {
                    "id": "pi_test",
                    "status": "succeeded",
                    "amount": 32000,
                    "amount_received": 32000,
                    "currency": "usd",
                    "metadata": {
                        "organization_id": "org_a",
                        "invoice_id": invoice["id"],
                        "payment_id": payment_id,
                    },
                }
            },
        }
        payload = json.dumps(event, separators=(",", ":")).encode()
        signature_header = stripe_signature(payload)
        invalid = client.post(
            "/api/v1/stripe/webhook",
            content=payload,
            headers={"Stripe-Signature": "t=1,v1=invalid"},
        )
        malformed_payload = json.dumps(
            {
                "id": "evt_malformed",
                "type": "payment_intent.succeeded",
                "data": {"object": {"id": "pi_test"}},
            },
            separators=(",", ":"),
        ).encode()
        malformed = client.post(
            "/api/v1/stripe/webhook",
            content=malformed_payload,
            headers={"Stripe-Signature": stripe_signature(malformed_payload)},
        )
        mismatched_event = {
            **event,
            "id": "evt_payment_amount_mismatch",
            "data": {
                "object": {
                    **event["data"]["object"],
                    "amount_received": 31999,
                }
            },
        }
        mismatched_payload = json.dumps(mismatched_event, separators=(",", ":")).encode()
        mismatched = client.post(
            "/api/v1/stripe/webhook",
            content=mismatched_payload,
            headers={"Stripe-Signature": stripe_signature(mismatched_payload)},
        )
        succeeded = client.post(
            "/api/v1/stripe/webhook",
            content=payload,
            headers={"Stripe-Signature": signature_header},
        )
        duplicate = client.post(
            "/api/v1/stripe/webhook",
            content=payload,
            headers={"Stripe-Signature": signature_header},
        )
        history = client.get(
            "/api/v1/clients/client_a/invoices", headers=development_headers("owner")
        )

    assert pending.status_code == 201
    assert pending.json()["status"] == "open"
    assert pending.json()["payments"][0]["status"] == "pending"
    assert pending.json()["payments"][0]["client_secret"] == "pi_test_secret"
    assert competing_payment.status_code == 409
    assert invalid.status_code == 400
    assert malformed.status_code == 400
    assert mismatched.status_code == 409
    assert succeeded.status_code == 200
    assert duplicate.status_code == 200
    assert history.json()[0]["status"] == "paid"

    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        assert database.execute(select(func.count(ClientPackage.id))).scalar_one() == 1
        assert database.execute(select(func.count(CreditLedgerEntry.id))).scalar_one() == 1
        assert (
            database.execute(
                select(func.count(FinancialEvent.id)).where(
                    FinancialEvent.provider_event_id == "evt_payment_succeeded"
                )
            ).scalar_one()
            == 1
        )


def test_stripe_refund_webhook_validates_totals_and_fulfills_once(
    seeded_factory: sessionmaker[TenantSession], monkeypatch
) -> None:
    gateway = FakeStripeGateway()
    monkeypatch.setattr(api, "get_stripe_gateway", lambda: gateway)
    with TestClient(app) as client:
        package = create_package(client)
        invoice = create_invoice(
            client, str(package["id"]), idempotency_key="stripe-refund-invoice"
        )
        pending = client.post(
            f"/api/v1/invoices/{invoice['id']}/payments",
            headers=development_headers("owner"),
            json={"provider": "stripe", "idempotency_key": "stripe-refund-payment"},
        ).json()
        payment_id = pending["payments"][0]["id"]
        payment_event = {
            "id": "evt_stripe_refund_payment",
            "type": "payment_intent.succeeded",
            "data": {
                "object": {
                    "id": "pi_test",
                    "status": "succeeded",
                    "amount": 32000,
                    "amount_received": 32000,
                    "currency": "usd",
                    "metadata": {
                        "organization_id": "org_a",
                        "invoice_id": invoice["id"],
                        "payment_id": payment_id,
                    },
                }
            },
        }
        payment_payload = json.dumps(payment_event, separators=(",", ":")).encode()
        paid = client.post(
            "/api/v1/stripe/webhook",
            content=payment_payload,
            headers={"Stripe-Signature": stripe_signature(payment_payload)},
        )
        refund_response = client.post(
            f"/api/v1/payments/{payment_id}/refunds",
            headers=development_headers("owner"),
            json={
                "amount_cents": 32000,
                "reason": "Customer requested cancellation",
                "idempotency_key": "stripe-refund",
            },
        )
        refund_id = refund_response.json()["refunds"][0]["id"]
        refund_event = {
            "id": "evt_refund_succeeded",
            "type": "refund.updated",
            "data": {
                "object": {
                    "id": "re_test",
                    "status": "succeeded",
                    "amount": 32000,
                    "currency": "usd",
                    "metadata": {
                        "organization_id": "org_a",
                        "invoice_id": invoice["id"],
                        "refund_id": refund_id,
                    },
                }
            },
        }
        mismatched_event = {
            **refund_event,
            "id": "evt_refund_amount_mismatch",
            "data": {
                "object": {
                    **refund_event["data"]["object"],
                    "amount": 31999,
                }
            },
        }
        mismatched_payload = json.dumps(mismatched_event, separators=(",", ":")).encode()
        mismatched = client.post(
            "/api/v1/stripe/webhook",
            content=mismatched_payload,
            headers={"Stripe-Signature": stripe_signature(mismatched_payload)},
        )
        refund_payload = json.dumps(refund_event, separators=(",", ":")).encode()
        refunded = client.post(
            "/api/v1/stripe/webhook",
            content=refund_payload,
            headers={"Stripe-Signature": stripe_signature(refund_payload)},
        )
        duplicate = client.post(
            "/api/v1/stripe/webhook",
            content=refund_payload,
            headers={"Stripe-Signature": stripe_signature(refund_payload)},
        )
        history = client.get(
            "/api/v1/clients/client_a/invoices", headers=development_headers("owner")
        ).json()
        commerce = client.get(
            "/api/v1/clients/client_a/commerce", headers=development_headers("specialist")
        ).json()

    assert paid.status_code == 200
    assert refund_response.status_code == 201
    assert refund_response.json()["refunds"][0]["status"] == "pending"
    assert mismatched.status_code == 409
    assert refunded.status_code == 200
    assert duplicate.status_code == 200
    assert history[0]["status"] == "refunded"
    assert history[0]["refunds"][0]["status"] == "succeeded"
    assert commerce["balances"] == [{"modality_id": "mod_a", "balance": 0}]


def test_zero_credit_membership_payment_fulfills_exactly_once(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        plan_response = client.post(
            "/api/v1/membership-plans",
            headers=development_headers(),
            json={
                "modality_id": None,
                "name": "Unlimited Recovery Monthly",
                "description": "Membership access without a credit grant",
                "price_cents": 14900,
                "billing_interval": "monthly",
                "included_credits": 0,
            },
        )
        assert plan_response.status_code == 201
        invoice = create_invoice(
            client,
            plan_response.json()["id"],
            item_type="membership",
            idempotency_key="membership-invoice",
        )
        paid = client.post(
            f"/api/v1/invoices/{invoice['id']}/payments",
            headers=development_headers("owner"),
            json={"provider": "cash", "idempotency_key": "membership-payment"},
        )
        retried = client.post(
            f"/api/v1/invoices/{invoice['id']}/payments",
            headers=development_headers("owner"),
            json={"provider": "cash", "idempotency_key": "membership-payment"},
        )
        payment_id = paid.json()["payments"][0]["id"]
        refunded = client.post(
            f"/api/v1/payments/{payment_id}/refunds",
            headers=development_headers("owner"),
            json={
                "amount_cents": paid.json()["total_cents"],
                "reason": "Customer requested cancellation",
                "idempotency_key": "membership-refund",
            },
        )

    assert paid.status_code == 201
    assert retried.status_code == 201
    assert refunded.status_code == 201
    assert refunded.json()["status"] == "refunded"
    assert paid.json()["lines"][0]["included_credits"] == 0
    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        membership = database.execute(select(ClientMembership)).scalar_one()
        assert membership.status.value == "canceled"
        assert database.execute(select(func.count(CreditLedgerEntry.id))).scalar_one() == 0


def test_external_reference_and_unconfigured_stripe_fail_closed(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        package = create_package(client)
        invoice = create_invoice(client, str(package["id"]))
        missing_reference = client.post(
            f"/api/v1/invoices/{invoice['id']}/payments",
            headers=development_headers("owner"),
            json={"provider": "external", "idempotency_key": "external-missing"},
        )
        stripe = client.post(
            f"/api/v1/invoices/{invoice['id']}/payments",
            headers=development_headers("owner"),
            json={"provider": "stripe", "idempotency_key": "stripe-unconfigured"},
        )
        external = client.post(
            f"/api/v1/invoices/{invoice['id']}/payments",
            headers=development_headers("owner"),
            json={
                "provider": "external",
                "external_reference": "terminal-1001",
                "idempotency_key": "external-payment",
            },
        )
        mismatched_reference = client.post(
            f"/api/v1/invoices/{invoice['id']}/payments",
            headers=development_headers("owner"),
            json={
                "provider": "external",
                "external_reference": "terminal-1002",
                "idempotency_key": "external-payment",
            },
        )

    assert missing_reference.status_code == 422
    assert stripe.status_code == 503
    assert external.status_code == 201
    assert mismatched_reference.status_code == 409
    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        assert database.execute(select(func.count(Payment.id))).scalar_one() == 1
        assert database.execute(select(func.count(Invoice.id))).scalar_one() == 1
        assert database.execute(select(func.count(ClientMembership.id))).scalar_one() == 0


def test_failed_stripe_payment_never_fulfills_or_transitions_to_success(
    seeded_factory: sessionmaker[TenantSession], monkeypatch
) -> None:
    monkeypatch.setattr(api, "get_stripe_gateway", FakeStripeGateway)
    with TestClient(app) as client:
        package = create_package(client)
        invoice = create_invoice(client, str(package["id"]), idempotency_key="failed-invoice")
        pending = client.post(
            f"/api/v1/invoices/{invoice['id']}/payments",
            headers=development_headers("owner"),
            json={"provider": "stripe", "idempotency_key": "failed-payment"},
        ).json()
        payment_id = pending["payments"][0]["id"]
        failed_event = {
            "id": "evt_payment_failed",
            "type": "payment_intent.payment_failed",
            "data": {
                "object": {
                    "id": "pi_test",
                    "status": "requires_payment_method",
                    "amount": 32000,
                    "amount_received": 0,
                    "currency": "usd",
                    "last_payment_error": {"message": "Card was declined"},
                    "metadata": {
                        "organization_id": "org_a",
                        "invoice_id": invoice["id"],
                        "payment_id": payment_id,
                    },
                }
            },
        }
        failed_payload = json.dumps(failed_event, separators=(",", ":")).encode()
        failed = client.post(
            "/api/v1/stripe/webhook",
            content=failed_payload,
            headers={"Stripe-Signature": stripe_signature(failed_payload)},
        )
        success_event = {
            **failed_event,
            "id": "evt_payment_late_success",
            "type": "payment_intent.succeeded",
            "data": {
                "object": {
                    "id": "pi_test",
                    "status": "succeeded",
                    "amount": 32000,
                    "amount_received": 32000,
                    "currency": "usd",
                    "metadata": failed_event["data"]["object"]["metadata"],
                }
            },
        }
        success_payload = json.dumps(success_event, separators=(",", ":")).encode()
        late_success = client.post(
            "/api/v1/stripe/webhook",
            content=success_payload,
            headers={"Stripe-Signature": stripe_signature(success_payload)},
        )
        commerce = client.get(
            "/api/v1/clients/client_a/commerce", headers=development_headers("specialist")
        )
        history = client.get(
            "/api/v1/clients/client_a/invoices", headers=development_headers("owner")
        )

    assert failed.status_code == 200
    assert late_success.status_code == 409
    assert commerce.json()["balances"] == []
    assert commerce.json()["packages"] == []
    assert history.json()[0]["status"] == "payment_failed"
    assert history.json()[0]["payments"][0]["failure_message"] == "Card was declined"


def test_canceled_stripe_payment_is_terminal_and_never_fulfills(
    monkeypatch, seeded_factory: sessionmaker[TenantSession]
) -> None:
    monkeypatch.setattr(api, "get_stripe_gateway", FakeStripeGateway)
    with TestClient(app) as client:
        package = create_package(client)
        invoice = create_invoice(client, str(package["id"]), idempotency_key="canceled-invoice")
        pending = client.post(
            f"/api/v1/invoices/{invoice['id']}/payments",
            headers=development_headers("owner"),
            json={"provider": "stripe", "idempotency_key": "canceled-payment"},
        ).json()
        payment_id = pending["payments"][0]["id"]
        event = {
            "id": "evt_payment_canceled",
            "type": "payment_intent.canceled",
            "data": {
                "object": {
                    "id": "pi_test",
                    "status": "canceled",
                    "amount": 32000,
                    "amount_received": 0,
                    "currency": "usd",
                    "metadata": {
                        "organization_id": "org_a",
                        "invoice_id": invoice["id"],
                        "payment_id": payment_id,
                    },
                }
            },
        }
        payload = json.dumps(event, separators=(",", ":")).encode()
        canceled = client.post(
            "/api/v1/stripe/webhook",
            content=payload,
            headers={"Stripe-Signature": stripe_signature(payload)},
        )
        history = client.get(
            "/api/v1/clients/client_a/invoices", headers=development_headers("owner")
        ).json()
        commerce = client.get(
            "/api/v1/clients/client_a/commerce", headers=development_headers("specialist")
        ).json()

    assert canceled.status_code == 200
    assert history[0]["status"] == "payment_failed"
    assert history[0]["payments"][0]["status"] == "canceled"
    assert commerce["packages"] == []
    assert commerce["balances"] == []


def test_refund_amount_limits_reject_partial_and_excessive_requests(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        package = create_package(client)
        invoice = create_invoice(client, str(package["id"]), idempotency_key="bounded-invoice")
        paid = client.post(
            f"/api/v1/invoices/{invoice['id']}/payments",
            headers=development_headers("owner"),
            json={"provider": "cash", "idempotency_key": "bounded-payment"},
        ).json()
        payment_id = paid["payments"][0]["id"]
        partial = client.post(
            f"/api/v1/payments/{payment_id}/refunds",
            headers=development_headers("owner"),
            json={
                "amount_cents": 1000,
                "reason": "Partial request",
                "idempotency_key": "partial-refund",
            },
        )
        excessive = client.post(
            f"/api/v1/payments/{payment_id}/refunds",
            headers=development_headers("owner"),
            json={
                "amount_cents": 32001,
                "reason": "Excessive request",
                "idempotency_key": "excessive-refund",
            },
        )

    assert partial.status_code == 409
    assert excessive.status_code == 409
    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        assert database.execute(select(func.count(Refund.id))).scalar_one() == 0


def test_financial_foreign_keys_and_totals_reject_invalid_records(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        database.add(
            Invoice(
                id="invoice_cross_tenant",
                organization_id="org_a",
                number="INV-CROSS",
                client_id="client_b",
                location_id="loc_a",
                status=InvoiceStatus.OPEN,
                currency="usd",
                subtotal_cents=1000,
                tax_cents=0,
                total_cents=1000,
                amount_paid_cents=0,
                amount_refunded_cents=0,
                idempotency_key="invoice:cross-tenant",
            )
        )
        with pytest.raises(IntegrityError):
            database.commit()
        database.rollback()
        bind_session_to_organization(database, "org_a")
        database.add(
            Invoice(
                id="invoice_bad_total",
                organization_id="org_a",
                number="INV-BADTOTAL",
                client_id="client_a",
                location_id="loc_a",
                status=InvoiceStatus.OPEN,
                currency="usd",
                subtotal_cents=1000,
                tax_cents=100,
                total_cents=1000,
                amount_paid_cents=0,
                amount_refunded_cents=0,
                idempotency_key="invoice:bad-total",
            )
        )
        with pytest.raises(IntegrityError):
            database.commit()


class CardGateway(FakeStripeGateway):
    def __init__(self) -> None:
        super().__init__()
        self.status = "requires_payment_method"
        self.accounts: list[str | None] = []

    def create_payment_intent(self, **kwargs: Any) -> StripePaymentIntent:
        self.accounts.append(kwargs.get("stripe_account"))
        return super().create_payment_intent(**kwargs)

    def retrieve_payment_intent(
        self, payment_intent_id: str, stripe_account: str | None = None
    ) -> StripePaymentIntent:
        self.accounts.append(stripe_account)
        received = self.amount_cents if self.status == "succeeded" else 0
        return StripePaymentIntent(
            payment_intent_id,
            "pi_test_secret",
            self.status,
            self.amount_cents,
            received,
            self.currency,
        )


def set_charges_enabled(factory: sessionmaker[TenantSession], enabled: bool) -> None:
    with factory() as session:
        organization = session.get(Organization, "org_a")
        assert organization is not None
        organization.stripe_charges_enabled = enabled
        session.commit()


def test_card_payments_require_a_connected_account_and_sync_on_it(
    seeded_factory: sessionmaker[TenantSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = CardGateway()
    monkeypatch.setattr(api, "get_stripe_gateway", lambda: gateway)
    set_charges_enabled(seeded_factory, False)
    with TestClient(app) as client:
        package = create_package(client)
        invoice = create_invoice(client, str(package["id"]))
        blocked = client.post(
            f"/api/v1/invoices/{invoice['id']}/payments",
            headers=development_headers("owner"),
            json={"provider": "stripe", "idempotency_key": "card-blocked"},
        )
        set_charges_enabled(seeded_factory, True)
        created = client.post(
            f"/api/v1/invoices/{invoice['id']}/payments",
            headers=development_headers("owner"),
            json={"provider": "stripe", "idempotency_key": "card-1"},
        )
        payment_id = created.json()["payments"][0]["id"]
        pending = client.post(
            f"/api/v1/payments/{payment_id}/sync", headers=development_headers("owner")
        )
        gateway.status = "succeeded"
        paid = client.post(
            f"/api/v1/payments/{payment_id}/sync", headers=development_headers("owner")
        )
        again = client.post(
            f"/api/v1/payments/{payment_id}/sync", headers=development_headers("owner")
        )

    assert blocked.status_code == 409
    assert "Connect a Stripe account" in blocked.json()["detail"]
    assert created.status_code == 201
    assert created.json()["payments"][0]["client_secret"] == "pi_test_secret"
    assert pending.json()["payments"][0]["status"] == "pending"
    assert paid.json()["payments"][0]["status"] == "succeeded"
    assert paid.json()["status"] == "paid"
    assert again.json()["status"] == "paid"
    assert again.json()["payments"][0]["status"] == "succeeded"
    assert set(gateway.accounts) == {"acct_test"}


def test_gateway_sends_the_connected_account_header(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_request(method: str, url: str, **kwargs: Any) -> httpx.Response:
        captured.update(method=method, url=url, headers=kwargs.get("headers") or {})
        return httpx.Response(
            200,
            json={
                "id": "pi_1",
                "client_secret": "secret",
                "status": "requires_payment_method",
                "amount": 500,
                "amount_received": 0,
                "currency": "usd",
            },
        )

    monkeypatch.setattr(payments.httpx, "request", fake_request)
    gateway = StripeGateway(Settings(stripe_secret_key="sk_test_fake"))
    gateway.retrieve_payment_intent("pi_1", stripe_account="acct_9")

    assert captured["headers"]["Stripe-Account"] == "acct_9"
    assert captured["url"].endswith("/v1/payment_intents/pi_1")
