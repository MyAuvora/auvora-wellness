from __future__ import annotations

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import sessionmaker

from app.booking import validate_staff
from app.database import TenantSession, bind_session_to_organization
from app.models import OrganizationMembership, OrganizationRole, StaffProfile, UserAccount


def test_staff_must_be_active_team_at_the_location(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with seeded_factory() as session:
        session.add(
            UserAccount(
                id="user_sam",
                clerk_user_id="clerk_sam",
                email="sam@example.invalid",
                full_name="Sam Rivera",
            )
        )
        session.flush()
        bind_session_to_organization(session, "org_a")
        session.add_all(
            [
                OrganizationMembership(
                    id="membership_sam",
                    organization_id="org_a",
                    user_id="user_sam",
                    role=OrganizationRole.SPECIALIST,
                ),
                StaffProfile(
                    id="staff_sam",
                    organization_id="org_a",
                    location_id="loc_a",
                    user_id="user_sam",
                    display_name="Sam Rivera",
                ),
            ]
        )
        session.flush()

        validate_staff(session, "org_a", "loc_a", "user_sam")
        with pytest.raises(HTTPException) as elsewhere:
            validate_staff(session, "org_a", "loc_other", "user_sam")
        with pytest.raises(HTTPException) as stranger:
            validate_staff(session, "org_a", "loc_a", "user_unknown")

    assert elsewhere.value.status_code == 422
    assert stranger.value.status_code == 404
