from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app import quickbooks
from app.config import get_settings
from app.database import TenantSession, bind_session_to_organization
from app.main import app
from app.models import (
    Invoice,
    InvoiceItemType,
    InvoiceLine,
    InvoiceStatus,
    Payment,
    PaymentProvider,
    PaymentStatus,
    ProductCategory,
    ProductOffer,
    QuickBooksConnection,
    QuickBooksSyncRecord,
    Refund,
    RefundStatus,
)
from app.quickbooks import QuickBooksClient, TokenSet


def headers(role: str = "owner", organization: str = "org_a") -> dict[str, str]:
    return {
        "X-Auvora-Dev-Organization": organization,
        "X-Auvora-Dev-Role": role,
        "X-Auvora-Dev-User": f"dev_{role}",
    }


class FakeQuickBooks(QuickBooksClient):
    def __init__(self) -> None:
        super().__init__(get_settings())
        self.created: list[tuple[str, dict[str, Any], str]] = []
        self.refreshed = 0
        self.revoked: list[str] = []
        self.fail_on: str | None = None

    def exchange_code(self, code: str) -> TokenSet:
        assert code == "auth-code"
        now = datetime.now(timezone.utc)
        return TokenSet(
            "access-1", "refresh-1", now + timedelta(hours=1), now + timedelta(days=100)
        )

    def refresh(self, refresh_token: str) -> TokenSet:
        assert refresh_token == "refresh-1"
        self.refreshed += 1
        now = datetime.now(timezone.utc)
        return TokenSet(
            "access-2", "refresh-2", now + timedelta(hours=1), now + timedelta(days=100)
        )

    def revoke(self, token: str) -> None:
        self.revoked.append(token)

    def company_name(self, realm_id: str, access_token: str) -> str:
        return "Harbor Books LLC"

    def query(self, realm_id: str, access_token: str, statement: str) -> dict[str, Any]:
        if "from Account" in statement and "Income" in statement:
            return {"Account": [{"Id": "79", "Name": "Services"}]}
        if "AccountType = 'Bank'" in statement:
            return {"Account": [{"Id": "35"}]}
        return {}

    def create(
        self, realm_id: str, access_token: str, entity: str, body: dict[str, Any], request_id: str
    ) -> dict[str, Any]:
        if entity == self.fail_on:
            raise quickbooks.QuickBooksError("QuickBooks: Business Validation Error")
        self.created.append((entity, body, request_id))
        return {"Id": str(len(self.created))}


@pytest.fixture
def books(monkeypatch: pytest.MonkeyPatch) -> FakeQuickBooks:
    settings = get_settings().model_copy(
        update={
            "quickbooks_client_id": "client-id",
            "quickbooks_client_secret": "client-secret",
            "quickbooks_token_key": Fernet.generate_key().decode(),
        }
    )
    monkeypatch.setattr(quickbooks, "get_settings", lambda: settings)
    fake = FakeQuickBooks()
    fake.settings = settings
    app.dependency_overrides[quickbooks.get_quickbooks_client] = lambda: fake
    yield fake
    app.dependency_overrides.pop(quickbooks.get_quickbooks_client, None)


def seed_sale(factory: sessionmaker[TenantSession]) -> None:
    now = datetime.now(timezone.utc)
    with factory() as database:
        bind_session_to_organization(database, "org_a")
        database.add(
            ProductOffer(
                id="prod_water",
                organization_id="org_a",
                name="Water",
                category=ProductCategory.RETAIL,
                price_cents=500,
                taxable=True,
            )
        )
        database.add(
            Invoice(
                id="inv_qb",
                organization_id="org_a",
                number="INV-1001",
                client_id="client_a",
                location_id="loc_a",
                status=InvoiceStatus.PARTIALLY_REFUNDED,
                subtotal_cents=1_000,
                discount_cents=100,
                tax_cents=59,
                total_cents=959,
                amount_paid_cents=959,
                amount_refunded_cents=500,
                idempotency_key="inv_qb",
                created_at=now,
            )
        )
        database.flush()
        database.add(
            InvoiceLine(
                id="line_qb",
                organization_id="org_a",
                invoice_id="inv_qb",
                item_type=InvoiceItemType.PRODUCT,
                product_offer_id="prod_water",
                description="Water",
                included_credits=0,
                quantity=2,
                unit_amount_cents=500,
                line_total_cents=1_000,
            )
        )
        database.add(
            Payment(
                id="pay_qb",
                organization_id="org_a",
                invoice_id="inv_qb",
                provider=PaymentProvider.CASH,
                status=PaymentStatus.SUCCEEDED,
                amount_cents=959,
                idempotency_key="pay_qb",
                processed_at=now,
            )
        )
        database.flush()
        database.add(
            Refund(
                id="refund_qb",
                organization_id="org_a",
                invoice_id="inv_qb",
                payment_id="pay_qb",
                status=RefundStatus.SUCCEEDED,
                amount_cents=500,
                idempotency_key="refund_qb",
                reason="Returned water",
                processed_at=now,
            )
        )
        database.commit()


def connect(client: TestClient) -> None:
    started = client.post("/api/v1/quickbooks/connect", headers=headers())
    assert started.status_code == 200
    url = started.json()["authorize_url"]
    assert url.startswith(quickbooks.AUTHORIZE_URL)
    assert "com.intuit.quickbooks.accounting" in url
    state = url.split("state=")[1].split("&")[0]
    from urllib.parse import unquote

    finished = client.post(
        "/api/v1/quickbooks/callback",
        headers=headers(),
        json={"code": "auth-code", "state": unquote(state), "realm_id": "9130"},
    )
    assert finished.status_code == 200, finished.text
    assert finished.json()["connected"] is True
    assert finished.json()["company_name"] == "Harbor Books LLC"


def test_not_configured_refuses_connect(seeded_factory: sessionmaker[TenantSession]) -> None:
    with TestClient(app) as client:
        state = client.get("/api/v1/quickbooks", headers=headers())
        refused = client.post("/api/v1/quickbooks/connect", headers=headers())
    assert state.status_code == 200
    assert state.json()["configured"] is False
    assert state.json()["connected"] is False
    assert refused.status_code == 409


def test_connect_sync_and_disconnect(
    seeded_factory: sessionmaker[TenantSession], books: FakeQuickBooks
) -> None:
    seed_sale(seeded_factory)
    with TestClient(app) as client:
        connect(client)
        with seeded_factory() as database:
            bind_session_to_organization(database, "org_a")
            stored = database.scalar(select(QuickBooksConnection))
            assert stored is not None
            assert "access-1" not in stored.access_token_encrypted
            assert "refresh-1" not in stored.refresh_token_encrypted
            stored.access_expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
            database.commit()

        synced = client.post("/api/v1/quickbooks/sync", headers=headers("manager"))
        assert synced.status_code == 200, synced.text
        assert synced.json() == {
            "customers": 1,
            "sales_receipts": 1,
            "refund_receipts": 1,
            "remaining": False,
            "error": "",
        }
        assert books.refreshed == 1
        entities = [entity for entity, _, _ in books.created]
        assert entities.count("Customer") == 1
        assert entities.count("SalesReceipt") == 1
        assert entities.count("RefundReceipt") == 1
        receipt = next(body for entity, body, _ in books.created if entity == "SalesReceipt")
        lines = receipt["Line"]
        assert receipt["DocNumber"] == "INV-1001"
        assert sum(
            line["Amount"] for line in lines if line["DetailType"] != "DiscountLineDetail"
        ) - sum(
            line["Amount"] for line in lines if line["DetailType"] == "DiscountLineDetail"
        ) == pytest.approx(9.59)
        refund = next(body for entity, body, _ in books.created if entity == "RefundReceipt")
        assert refund["DepositToAccountRef"] == {"value": "35"}
        assert refund["Line"][0]["Amount"] == 5.0

        again = client.post("/api/v1/quickbooks/sync", headers=headers())
        assert again.json()["sales_receipts"] == 0
        assert again.json()["refund_receipts"] == 0
        status = client.get("/api/v1/quickbooks", headers=headers()).json()
        assert status["synced_sales"] == 1
        assert status["synced_refunds"] == 1
        assert status["synced_customers"] == 1

        removed = client.delete("/api/v1/quickbooks", headers=headers())
        assert removed.status_code == 204
        assert books.revoked == ["refresh-2"]
        assert client.get("/api/v1/quickbooks", headers=headers()).json()["connected"] is False


def test_sync_error_is_saved_and_retried(
    seeded_factory: sessionmaker[TenantSession], books: FakeQuickBooks
) -> None:
    seed_sale(seeded_factory)
    books.fail_on = "SalesReceipt"
    with TestClient(app) as client:
        connect(client)
        failed = client.post("/api/v1/quickbooks/sync", headers=headers())
        assert failed.json()["error"].startswith("QuickBooks:")
        assert client.get("/api/v1/quickbooks", headers=headers()).json()["last_error"]
        books.fail_on = None
        retried = client.post("/api/v1/quickbooks/sync", headers=headers())
        assert retried.status_code == 200, retried.text
        assert retried.json()["sales_receipts"] == 1
        assert client.get("/api/v1/quickbooks", headers=headers()).json()["last_error"] == ""


def test_only_owners_and_managers_connect_and_state_is_bound(
    seeded_factory: sessionmaker[TenantSession], books: FakeQuickBooks
) -> None:
    with TestClient(app) as client:
        assert (
            client.post("/api/v1/quickbooks/connect", headers=headers("front_desk")).status_code
            == 403
        )
        assert (
            client.post("/api/v1/quickbooks/sync", headers=headers("specialist")).status_code == 403
        )
        assert client.get("/api/v1/quickbooks", headers=headers("front_desk")).status_code == 403
        url = client.post("/api/v1/quickbooks/connect", headers=headers()).json()["authorize_url"]
        from urllib.parse import unquote

        state = unquote(url.split("state=")[1].split("&")[0])
        other_studio = client.post(
            "/api/v1/quickbooks/callback",
            headers=headers(organization="org_b"),
            json={"code": "auth-code", "state": state, "realm_id": "9130"},
        )
        forged = client.post(
            "/api/v1/quickbooks/callback",
            headers=headers(),
            json={"code": "auth-code", "state": state[:-2] + "00", "realm_id": "9130"},
        )
    assert other_studio.status_code == 400
    assert forged.status_code == 400
    with seeded_factory() as database:
        bind_session_to_organization(database, "org_b")
        assert database.scalar(select(QuickBooksSyncRecord)) is None


def test_refunds_of_older_sales_sync_and_test_cards_never_do(
    seeded_factory: sessionmaker[TenantSession], books: FakeQuickBooks
) -> None:
    seed_sale(seeded_factory)
    long_ago = datetime.now(timezone.utc) - timedelta(days=60)
    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        invoice = database.get(Invoice, "inv_qb")
        payment = database.get(Payment, "pay_qb")
        assert invoice is not None and payment is not None
        invoice.created_at = long_ago
        payment.processed_at = long_ago
        database.commit()
    with TestClient(app) as client:
        connect(client)
        synced = client.post("/api/v1/quickbooks/sync", headers=headers()).json()
        assert synced["sales_receipts"] == 0
        assert synced["refund_receipts"] == 1
    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        payment = database.get(Payment, "pay_qb")
        assert payment is not None
        payment.processed_at = datetime.now(timezone.utc)
        payment.provider_payment_id = "demo_card_pay_qb"
        database.query(QuickBooksSyncRecord).filter(
            QuickBooksSyncRecord.entity_type == "refund_receipt"
        ).delete()
        database.commit()
    with TestClient(app) as client:
        again = client.post("/api/v1/quickbooks/sync", headers=headers()).json()
    assert again["sales_receipts"] == 0
    assert again["refund_receipts"] == 0


def test_older_invoice_paid_after_start_date_syncs_on_payment_date(
    seeded_factory: sessionmaker[TenantSession], books: FakeQuickBooks
) -> None:
    seed_sale(seeded_factory)
    with seeded_factory() as database:
        bind_session_to_organization(database, "org_a")
        invoice = database.get(Invoice, "inv_qb")
        assert invoice is not None
        invoice.created_at = datetime.now(timezone.utc) - timedelta(days=60)
        database.commit()
    with TestClient(app) as client:
        connect(client)
        synced = client.post("/api/v1/quickbooks/sync", headers=headers()).json()
    assert synced["sales_receipts"] == 1
    receipt = next(body for entity, body, _ in books.created if entity == "SalesReceipt")
    assert receipt["TxnDate"] >= (datetime.now(timezone.utc) - timedelta(days=2)).date().isoformat()
