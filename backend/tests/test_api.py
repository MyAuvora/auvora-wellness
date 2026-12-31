from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app import main
from app.database import TenantSession
from app.main import app


def development_headers(role: str = "owner") -> dict[str, str]:
    return {
        "X-Auvora-Dev-Organization": "org_a",
        "X-Auvora-Dev-Role": role,
        "X-Auvora-Dev-User": f"dev_{role}",
    }


def test_health_reports_database_ready(
    session_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        response = client.get("/health")
        live_response = client.get("/health/live")
        ready_response = client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "healthy",
        "service": "auvora-wellness-backend",
    }
    assert live_response.json()["status"] == "live"
    assert ready_response.json()["status"] == "ready"


def test_readiness_fails_without_exposing_database_details(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class UnavailableEngine:
        def connect(self) -> None:
            raise OperationalError("SELECT 1", {}, RuntimeError("database password leaked"))

    monkeypatch.setattr(main, "engine", UnavailableEngine())
    caplog.set_level(logging.WARNING, logger="uvicorn.error")
    with TestClient(app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "unhealthy",
        "service": "auvora-wellness-backend",
    }
    assert "password" not in response.text
    assert "password" not in caplog.text


def test_requests_receive_security_headers_and_trace_ids(
    session_factory: sessionmaker[TenantSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    with TestClient(app) as client:
        response = client.get(
            "/health/live?credential=do-not-log",
            headers={"X-Request-ID": "recovery-test-123"},
        )
        generated = client.get("/health/live", headers={"X-Request-ID": "invalid request id"})

    assert response.headers["X-Request-ID"] == "recovery-test-123"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert response.headers["Permissions-Policy"] == "camera=(), geolocation=(), microphone=()"
    assert generated.headers["X-Request-ID"] != "invalid request id"
    assert len(generated.headers["X-Request-ID"]) == 32
    assert '"path":"/health/live"' in caplog.text
    assert '"request_id":"recovery-test-123"' in caplog.text
    assert "do-not-log" not in caplog.text


def test_trusted_hosts_reject_unconfigured_hosts() -> None:
    with TestClient(app) as client:
        response = client.get("/health/live", headers={"Host": "untrusted.example.com"})

    assert response.status_code == 400


def test_production_responses_include_transport_security_headers() -> None:
    with TestClient(app) as client:
        original_environment = main.settings.environment
        main.settings.environment = "production"
        try:
            response = client.get("/health/live")
        finally:
            main.settings.environment = original_environment

    assert response.headers["Content-Security-Policy"] == (
        "default-src 'none'; frame-ancestors 'none'"
    )
    assert response.headers["Strict-Transport-Security"] == ("max-age=63072000; includeSubDomains")


def test_unhandled_errors_return_generic_traced_responses(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def fail_readiness() -> tuple[dict[str, str], int]:
        raise RuntimeError("sensitive failure detail")

    monkeypatch.setattr(main, "_readiness", fail_readiness)
    caplog.set_level(logging.ERROR, logger="uvicorn.error")
    with TestClient(app) as client:
        response = client.get("/health/ready", headers={"X-Request-ID": "failed-request"})

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert response.headers["X-Request-ID"] == "failed-request"
    assert "sensitive failure detail" not in caplog.text
    assert '"status_code":500' in caplog.text


def test_owner_session_and_dashboard_are_tenant_scoped(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        session_response = client.get("/api/v1/session", headers=development_headers())
        dashboard_response = client.get("/api/v1/dashboard", headers=development_headers())
        resource_response = client.get("/api/v1/resources", headers=development_headers())

    assert session_response.status_code == 200
    assert session_response.json()["organization_name"] == "Unwind Chiropractic & Wellness"
    assert dashboard_response.status_code == 200
    assert dashboard_response.json()["studio_name"] == "Unwind Chiropractic & Wellness"
    assert dashboard_response.json()["location_count"] == 1
    assert resource_response.status_code == 200
    assert resource_response.json() == [
        {
            "id": "res_a",
            "location_id": "loc_a",
            "modality_id": "mod_a",
            "name": "Float Suite 1",
            "kind": "room",
            "status": "available",
            "capacity": 1,
            "notes": "",
        }
    ]


def test_missing_identity_is_rejected(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        response = client.get("/api/v1/session")

    assert response.status_code == 401


def test_client_role_cannot_read_owner_dashboard(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        response = client.get("/api/v1/dashboard", headers=development_headers("client"))

    assert response.status_code == 403
    assert "report:read" in response.json()["detail"]


def test_owner_can_create_search_and_update_client(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        created = client.post(
            "/api/v1/clients",
            headers=development_headers(),
            json={
                "first_name": "  Avery ",
                "last_name": " Stone ",
                "email": " AVERY@EXAMPLE.COM ",
                "phone": " 407-555-0199 ",
                "home_location_id": "loc_a",
                "notes": "Prefers evening sessions",
            },
        )
        client_id = created.json()["id"]
        updated = client.patch(
            f"/api/v1/clients/{client_id}",
            headers=development_headers(),
            json={"phone": "407-555-0101", "status": "inactive", "home_location_id": None},
        )
        search = client.get(
            "/api/v1/clients?query=avery&status=inactive", headers=development_headers()
        )

    assert created.status_code == 201
    assert created.json()["email"] == "avery@example.com"
    assert created.json()["status"] == "active"
    assert updated.status_code == 200
    assert updated.json()["phone"] == "407-555-0101"
    assert updated.json()["status"] == "inactive"
    assert updated.json()["home_location_id"] is None
    assert search.status_code == 200
    assert [entry["id"] for entry in search.json()] == [client_id]


def test_client_management_rejects_duplicates_and_cross_tenant_locations(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        duplicate = client.post(
            "/api/v1/clients",
            headers=development_headers(),
            json={
                "first_name": "Other",
                "last_name": "Maya",
                "email": "maya@example.invalid",
            },
        )
        cross_tenant = client.post(
            "/api/v1/clients",
            headers=development_headers(),
            json={
                "first_name": "Taylor",
                "last_name": "Reed",
                "email": "taylor@example.com",
                "home_location_id": "loc_b",
            },
        )

    assert duplicate.status_code == 409
    assert cross_tenant.status_code == 404


def test_owner_can_create_update_resource_and_service(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        resource = client.post(
            "/api/v1/resources",
            headers=development_headers(),
            json={
                "location_id": "loc_a",
                "modality_id": "mod_a",
                "name": "Float Suite 2",
                "kind": "room",
                "capacity": 1,
                "notes": "Accessible suite",
            },
        )
        resource_id = resource.json()["id"]
        service = client.post(
            "/api/v1/services",
            headers=development_headers(),
            json={
                "location_id": "loc_a",
                "modality_id": "mod_a",
                "name": "Extended Float",
                "description": "Ninety-minute session",
                "duration_minutes": 90,
                "setup_buffer_minutes": 10,
                "turnaround_buffer_minutes": 20,
                "price_cents": 10900,
                "resource_ids": [resource_id],
            },
        )
        service_id = service.json()["id"]
        updated_resource = client.patch(
            f"/api/v1/resources/{resource_id}",
            headers=development_headers(),
            json={"status": "maintenance", "notes": "Filter replacement"},
        )
        updated_service = client.patch(
            f"/api/v1/services/{service_id}",
            headers=development_headers(),
            json={"price_cents": 11900, "active": False, "resource_ids": [resource_id]},
        )

    assert resource.status_code == 201
    assert resource.json()["status"] == "available"
    assert service.status_code == 201
    assert service.json()["total_block_minutes"] == 120
    assert updated_resource.status_code == 200
    assert updated_resource.json()["status"] == "maintenance"
    assert updated_service.status_code == 200
    assert updated_service.json()["price_cents"] == 11900
    assert updated_service.json()["active"] is False


def test_catalog_management_rejects_cross_tenant_resources(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/services",
            headers=development_headers(),
            json={
                "location_id": "loc_a",
                "modality_id": "mod_a",
                "name": "Invalid Service",
                "duration_minutes": 45,
                "resource_ids": ["res_b"],
            },
        )

    assert response.status_code == 422
    assert response.json()["detail"] == (
        "Compatible resources must belong to the selected location and modality"
    )


def test_roles_cannot_escalate_management_permissions(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        client_response = client.post(
            "/api/v1/clients",
            headers=development_headers("specialist"),
            json={"first_name": "Sam", "last_name": "Park", "email": "sam@example.com"},
        )
        resource_response = client.patch(
            "/api/v1/resources/res_a",
            headers=development_headers("specialist"),
            json={"status": "maintenance"},
        )

    assert client_response.status_code == 403
    assert resource_response.status_code == 403
