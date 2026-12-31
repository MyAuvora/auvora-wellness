from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.database import TenantSession
from app.main import app


def headers(role: str = "owner", user: str = "") -> dict[str, str]:
    values = {"X-Auvora-Dev-Organization": "org_a", "X-Auvora-Dev-Role": role}
    if user:
        values["X-Auvora-Dev-User"] = user
    return values


def test_invited_staff_is_provisioned_on_first_sign_in(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        invited = client.post(
            "/api/v1/team/invitations",
            headers=headers(),
            json={
                "email": "Dev_New_Desk@example.invalid",
                "full_name": "New Desk",
                "role": "front_desk",
                "location_ids": ["loc_a"],
            },
        )
        pending = client.get("/api/v1/team", headers=headers())
        session = client.get("/api/v1/session", headers=headers("front_desk", "dev_new_desk"))
        team = client.get("/api/v1/team", headers=headers())

    assert invited.status_code == 201
    assert invited.json()["email"] == "dev_new_desk@example.invalid"
    assert [item["id"] for item in pending.json()["invitations"]] == [invited.json()["id"]]
    assert session.status_code == 200
    assert session.json()["role"] == "front_desk"
    assert session.json()["location_ids"] == ["loc_a"]
    assert team.json()["invitations"] == []
    member = next(
        row for row in team.json()["members"] if row["email"] == "dev_new_desk@example.invalid"
    )
    assert member["role"] == "front_desk"
    assert member["location_ids"] == ["loc_a"]


def test_team_member_updates_and_guards(seeded_factory: sessionmaker[TenantSession]) -> None:
    with TestClient(app) as client:
        client.post(
            "/api/v1/team/invitations",
            headers=headers(),
            json={
                "email": "dev_spec@example.invalid",
                "role": "specialist",
                "location_ids": ["loc_a"],
            },
        )
        client.get("/api/v1/session", headers=headers("specialist", "dev_spec"))
        members = client.get("/api/v1/team", headers=headers()).json()["members"]
        membership_id = next(
            row["membership_id"] for row in members if row["email"] == "dev_spec@example.invalid"
        )
        promoted = client.patch(
            f"/api/v1/team/members/{membership_id}",
            headers=headers(),
            json={"role": "manager", "location_ids": ["loc_a"]},
        )
        deactivated = client.patch(
            f"/api/v1/team/members/{membership_id}", headers=headers(), json={"active": False}
        )
        blocked = client.get("/api/v1/session", headers=headers("manager", "dev_spec"))
        no_location = client.post(
            "/api/v1/team/invitations",
            headers=headers(),
            json={"email": "x@example.invalid", "role": "front_desk", "location_ids": []},
        )
        manager_owner = client.post(
            "/api/v1/team/invitations",
            headers=headers("manager"),
            json={"email": "y@example.invalid", "role": "owner"},
        )
        duplicate = client.post(
            "/api/v1/team/invitations",
            headers=headers(),
            json={"email": "dev_spec@example.invalid", "role": "owner"},
        )
        front_desk = client.post(
            "/api/v1/team/invitations",
            headers=headers("front_desk"),
            json={"email": "z@example.invalid", "role": "manager"},
        )

    assert promoted.status_code == 200
    assert promoted.json()["role"] == "manager"
    assert promoted.json()["location_ids"] == ["loc_a"]
    assert deactivated.json()["active"] is False
    assert blocked.status_code == 403
    assert no_location.status_code == 422
    assert manager_owner.status_code == 403
    assert duplicate.status_code == 409
    assert front_desk.status_code == 403
