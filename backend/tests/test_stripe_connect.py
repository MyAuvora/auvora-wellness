from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app import studio_settings
from app.config import Settings
from app.database import TenantSession
from app.main import app
from app.payments import StripeAccountResponse, StripeGateway


def development_headers(role: str = "owner") -> dict[str, str]:
    return {
        "X-Auvora-Dev-Organization": "org_a",
        "X-Auvora-Dev-Role": role,
        "X-Auvora-Dev-User": f"dev_{role}",
    }


class ConnectGateway(StripeGateway):
    def __init__(self) -> None:
        super().__init__(
            Settings(stripe_secret_key="sk_test_fake", stripe_api_base="https://stripe.invalid")
        )
        self.charges_enabled = False
        self.created = 0
        self.return_url = ""

    def create_connected_account(
        self, *, business_name: str, organization_id: str, idempotency_key: str
    ) -> StripeAccountResponse:
        self.created += 1
        return StripeAccountResponse(id="acct_new", charges_enabled=False)

    def retrieve_account(self, account_id: str) -> StripeAccountResponse:
        return StripeAccountResponse(
            id=account_id,
            charges_enabled=self.charges_enabled,
            details_submitted=self.charges_enabled,
        )

    def create_account_link(self, *, account_id: str, refresh_url: str, return_url: str) -> str:
        self.return_url = return_url
        return f"https://connect.stripe.test/{account_id}"


def test_owner_connects_and_refreshes_a_stripe_account(
    seeded_factory: sessionmaker[TenantSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = ConnectGateway()
    monkeypatch.setattr(studio_settings, "get_stripe_gateway", lambda: gateway)
    path = "/api/v1/settings/payments"
    with TestClient(app) as client:
        before = client.get(path, headers=development_headers())
        denied = client.post(f"{path}/stripe/connect", headers=development_headers("front_desk"))
        first = client.post(f"{path}/stripe/connect", headers=development_headers())
        second = client.post(f"{path}/stripe/connect", headers=development_headers())
        pending = client.post(f"{path}/stripe/refresh", headers=development_headers())
        gateway.charges_enabled = True
        ready = client.post(f"{path}/stripe/refresh", headers=development_headers())

    assert before.json() == {
        "platform_configured": True,
        "publishable_key": "",
        "stripe_account_id": None,
        "charges_enabled": False,
        "demo_mode": False,
    }
    assert denied.status_code == 403
    assert first.json() == {"url": "https://connect.stripe.test/acct_new"}
    assert second.json() == first.json()
    assert gateway.created == 1
    assert gateway.return_url.endswith("/settings?stripe=return")
    assert pending.json()["stripe_account_id"] == "acct_new"
    assert pending.json()["charges_enabled"] is False
    assert ready.json()["charges_enabled"] is True
