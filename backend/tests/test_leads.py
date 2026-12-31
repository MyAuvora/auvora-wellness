from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.database import TenantSession
from app.main import app


def headers(role: str = "owner") -> dict[str, str]:
    return {"X-Auvora-Dev-Organization": "org_a", "X-Auvora-Dev-Role": role}


def test_lead_capture_follow_up_and_conversion(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        created = client.post(
            "/api/v1/leads",
            headers=headers(),
            json={
                "first_name": "Rosa",
                "last_name": "Diaz",
                "email": " Rosa.Diaz@Example.com ",
                "source": "website",
                "interest": "Float intro",
                "location_id": "loc_a",
            },
        )
        lead_id = created.json()["id"]
        followed = client.post(
            f"/api/v1/leads/{lead_id}/follow-ups",
            headers=headers(),
            json={"note": "Called, wants a weekend slot", "next_follow_up_on": "2030-01-05"},
        )
        found = client.get("/api/v1/leads?query=rosa diaz", headers=headers())
        won_directly = client.patch(
            f"/api/v1/leads/{lead_id}", headers=headers(), json={"stage": "won"}
        )
        converted = client.post(f"/api/v1/leads/{lead_id}/convert", headers=headers())
        again = client.post(f"/api/v1/leads/{lead_id}/convert", headers=headers())
        new_client = client.get("/api/v1/clients?query=rosa.diaz", headers=headers()).json()[0]

    assert created.status_code == 201
    assert created.json()["email"] == "rosa.diaz@example.com"
    assert followed.json()["stage"] == "contacted"
    assert followed.json()["next_follow_up_on"] == "2030-01-05"
    assert "Called, wants a weekend slot" in followed.json()["notes"]
    assert [row["id"] for row in found.json()] == [lead_id]
    assert won_directly.status_code == 422
    assert converted.status_code == 200
    assert converted.json()["existing_client"] is False
    assert converted.json()["lead"]["stage"] == "won"
    assert again.status_code == 409
    assert new_client["id"] == converted.json()["client_id"]
    assert new_client["email"] == "rosa.diaz@example.com"
    assert new_client["home_location_id"] == "loc_a"


def test_lead_conversion_requires_contact_and_permissions(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        lead_id = client.post(
            "/api/v1/leads", headers=headers(), json={"first_name": "Walk", "phone": "555"}
        ).json()["id"]
        missing_email = client.post(f"/api/v1/leads/{lead_id}/convert", headers=headers())
        maintenance = client.post(
            "/api/v1/leads", headers=headers("maintenance"), json={"first_name": "Nope"}
        )
        lost = client.post(
            f"/api/v1/leads/{lead_id}/follow-ups",
            headers=headers(),
            json={"note": "Not interested", "stage": "lost"},
        )
        lost_only = client.get("/api/v1/leads?stage=lost", headers=headers())

    assert missing_email.status_code == 422
    assert maintenance.status_code == 403
    assert lost.json()["stage"] == "lost"
    assert [row["id"] for row in lost_only.json()] == [lead_id]
