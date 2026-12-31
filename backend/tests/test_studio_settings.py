from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.database import TenantSession
from app.main import app


def headers(role: str = "owner") -> dict[str, str]:
    return {"X-Auvora-Dev-Organization": "org_a", "X-Auvora-Dev-Role": role}


def test_owner_updates_studio_details(seeded_factory: sessionmaker[TenantSession]) -> None:
    with TestClient(app) as client:
        updated = client.patch(
            "/api/v1/settings/organization",
            headers=headers(),
            json={"name": "Renamed Studio", "timezone": "America/Chicago"},
        )
        invalid = client.patch(
            "/api/v1/settings/organization", headers=headers(), json={"timezone": "Mars/Base"}
        )
        manager = client.patch(
            "/api/v1/settings/organization", headers=headers("manager"), json={"name": "Nope"}
        )
        overview = client.get("/api/v1/settings", headers=headers())
        session = client.get("/api/v1/session", headers=headers())

    assert updated.status_code == 200
    assert invalid.status_code == 422
    assert manager.status_code == 403
    assert overview.json()["organization"]["name"] == "Renamed Studio"
    assert overview.json()["can_manage_organization"] is True
    assert session.json()["timezone"] == "America/Chicago"


def test_location_create_update_and_hours(seeded_factory: sessionmaker[TenantSession]) -> None:
    with TestClient(app) as client:
        created = client.post(
            "/api/v1/settings/locations",
            headers=headers(),
            json={"name": "Lake Nona Studio", "city": "Orlando", "phone": "407-555-0100"},
        )
        location_id = created.json()["id"]
        hours = created.json()["hours"]
        hours[0] = {"day_of_week": 0, "closed": True, "opens_at": "08:00", "closes_at": "20:00"}
        hours[5] = {"day_of_week": 5, "closed": False, "opens_at": "09:30", "closes_at": "14:00"}
        saved_hours = client.put(
            f"/api/v1/settings/locations/{location_id}/hours",
            headers=headers(),
            json={"days": hours},
        )
        bad_hours = client.put(
            f"/api/v1/settings/locations/{location_id}/hours",
            headers=headers(),
            json={"days": [{**row, "opens_at": "18:00", "closes_at": "09:00"} for row in hours]},
        )
        renamed = client.patch(
            f"/api/v1/settings/locations/{location_id}",
            headers=headers(),
            json={"name": "Lake Nona", "postal_code": "32827"},
        )
        front_desk = client.patch(
            f"/api/v1/settings/locations/{location_id}",
            headers=headers("front_desk"),
            json={"name": "Nope"},
        )
        out_of_scope = client.patch(
            f"/api/v1/settings/locations/{location_id}",
            headers=headers("manager"),
            json={"name": "Nope"},
        )
        closed = client.patch(
            f"/api/v1/settings/locations/{location_id}", headers=headers(), json={"active": False}
        )
        bookable = client.get("/api/v1/locations", headers=headers())

    assert created.status_code == 201
    assert created.json()["slug"] == "lake-nona-studio"
    assert len(hours) == 7
    assert saved_hours.status_code == 200
    assert saved_hours.json()["hours"][0]["closed"] is True
    assert saved_hours.json()["hours"][5]["opens_at"] == "09:30:00"
    assert bad_hours.status_code == 422
    assert renamed.json()["name"] == "Lake Nona"
    assert renamed.json()["postal_code"] == "32827"
    assert front_desk.status_code == 403
    assert out_of_scope.status_code == 404
    assert closed.json()["active"] is False
    assert location_id not in [row["id"] for row in bookable.json()]
