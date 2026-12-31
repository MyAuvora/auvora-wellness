from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.database import TenantSession
from app.main import app


def signup_headers(user: str = "new_owner") -> dict[str, str]:
    return {
        "X-Auvora-Dev-Organization": "signup",
        "X-Auvora-Dev-Role": "client",
        "X-Auvora-Dev-User": user,
    }


def owner_headers(organization_id: str, user: str = "new_owner") -> dict[str, str]:
    return {
        "X-Auvora-Dev-Organization": organization_id,
        "X-Auvora-Dev-Role": "owner",
        "X-Auvora-Dev-User": user,
    }


def test_new_owner_creates_a_studio_and_sees_the_checklist(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        created = client.post(
            "/api/v1/signup/studio",
            headers=signup_headers(),
            json={"studio_name": "Unwind Chiropractic", "timezone": "America/Chicago"},
        )
        assert created.status_code == 201, created.text
        body = created.json()
        assert body["slug"] == "unwind-chiropractic-2"
        session = client.get("/api/v1/session", headers=owner_headers(body["organization_id"]))
        setup = client.get("/api/v1/signup/setup", headers=owner_headers(body["organization_id"]))
        other_studio = client.get("/api/v1/signup/setup", headers=owner_headers("org_a"))
        modalities = client.get(
            "/api/v1/modalities", headers=owner_headers(body["organization_id"])
        )
        invite = client.post(
            "/api/v1/team/invitations",
            headers=owner_headers(body["organization_id"]),
            json={
                "email": "desk@example.com",
                "role": "front_desk",
                "location_ids": session.json()["location_ids"],
            },
        )
        assert invite.status_code == 201, invite.text
        invited = client.get("/api/v1/signup/setup", headers=owner_headers(body["organization_id"]))
        revoked = client.delete(
            f"/api/v1/team/invitations/{invite.json()['id']}",
            headers=owner_headers(body["organization_id"]),
        )
        after_revoke = client.get(
            "/api/v1/signup/setup", headers=owner_headers(body["organization_id"])
        )

    assert session.status_code == 200, session.text
    assert session.json()["role"] == "owner"
    assert len(session.json()["location_ids"]) == 1
    assert setup.status_code == 200
    assert setup.json()["complete"] is False
    assert [step["done"] for step in setup.json()["steps"]] == [False] * 6
    assert other_studio.status_code == 403
    assert len(modalities.json()) == 5
    assert setup.json()["organization_id"] == body["organization_id"]

    def team_done(response: object) -> bool:
        steps = response.json()["steps"]  # type: ignore[attr-defined]
        return next(step["done"] for step in steps if step["key"] == "team")

    assert team_done(invited) is True
    assert revoked.status_code == 204
    assert team_done(after_revoke) is False


def test_signup_validates_and_limits_studios(seeded_factory: sessionmaker[TenantSession]) -> None:
    with TestClient(app) as client:
        bad_zone = client.post(
            "/api/v1/signup/studio",
            headers=signup_headers(),
            json={"studio_name": "Cold Lab", "timezone": "Mars/Base"},
        )
        statuses = [
            client.post(
                "/api/v1/signup/studio",
                headers=signup_headers(),
                json={"studio_name": f"Cold Lab {index}"},
            ).status_code
            for index in range(4)
        ]
        front_desk = client.get(
            "/api/v1/signup/setup",
            headers={"X-Auvora-Dev-Organization": "org_a", "X-Auvora-Dev-Role": "front_desk"},
        )

    assert bad_zone.status_code == 422
    assert statuses == [201, 201, 201, 429]
    assert front_desk.status_code == 403
