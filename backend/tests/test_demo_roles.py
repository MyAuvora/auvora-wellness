from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.database import TenantSession
from app.main import app

OWNER = {
    "X-Auvora-Dev-Organization": "org_a",
    "X-Auvora-Dev-Role": "owner",
    "X-Auvora-Dev-User": "dev_owner",
}


@pytest.fixture
def demo_studio(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("DEMO_ORGANIZATION_SLUG", "unwind-chiropractic")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_owner_of_demo_studio_can_view_as_each_role(
    seeded_factory: sessionmaker[TenantSession], demo_studio: None
) -> None:
    with TestClient(app) as client:
        own = client.get("/api/v1/session", headers=OWNER)
        manager = client.get("/api/v1/session", headers={**OWNER, "X-Auvora-Demo-Role": "manager"})
        front_desk_refund = client.get(
            "/api/v1/reports/insights", headers={**OWNER, "X-Auvora-Demo-Role": "front_desk"}
        )
        portal = client.get(
            "/api/v1/client-portal/profile", headers={**OWNER, "X-Auvora-Demo-Role": "client"}
        )

    assert own.json()["demo_available"] is True
    assert manager.json()["role"] == "manager"
    assert manager.json()["location_ids"] == ["loc_a"]
    assert front_desk_refund.status_code == 403
    assert portal.status_code == 200
    assert portal.json()["id"] == "client_a"


def test_role_switching_is_blocked_outside_the_demo_studio(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        session = client.get("/api/v1/session", headers=OWNER)
        switched = client.get("/api/v1/session", headers={**OWNER, "X-Auvora-Demo-Role": "manager"})

    assert session.json()["demo_available"] is False
    assert switched.status_code == 403


def test_non_owners_cannot_switch_roles(
    seeded_factory: sessionmaker[TenantSession], demo_studio: None
) -> None:
    headers = {**OWNER, "X-Auvora-Dev-Role": "front_desk", "X-Auvora-Demo-Role": "owner"}
    with TestClient(app) as client:
        response = client.get("/api/v1/session", headers=headers)

    assert response.status_code == 403
