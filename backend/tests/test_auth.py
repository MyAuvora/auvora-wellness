from __future__ import annotations

import pytest

from app.auth import (
    AuthenticationError,
    _identity_from_claims,
    development_identity,
    normalize_role,
)
from app.config import Settings
from app.models import OrganizationRole


def test_role_normalization_supports_clerk_org_prefix() -> None:
    assert normalize_role("org:front_desk") is OrganizationRole.FRONT_DESK


def test_development_identity_is_disabled_in_production() -> None:
    settings = Settings(environment="production", allow_development_identity=True)

    with pytest.raises(AuthenticationError, match="disabled"):
        development_identity("org_a", "owner", "dev_owner", settings)


def test_production_runtime_configuration_fails_closed() -> None:
    settings = Settings(
        environment="production",
        database_url="postgresqlnotreal://app:secret@db/recovery",
        migration_database_url="sqlite:///recovery.db",
        clerk_issuer="",
        clerk_audience="",
        allowed_origins="https://user:password@recovery.example.com/path",
        allowed_hosts="*.example.com",
        allow_development_identity=True,
    )

    with pytest.raises(RuntimeError) as error:
        settings.validate_runtime()

    message = str(error.value)
    assert "PostgreSQL" in message
    assert "MIGRATION_DATABASE_URL must use PostgreSQL" in message
    assert "CLERK_ISSUER" in message
    assert "CLERK_AUDIENCE" in message
    assert "Development identities" in message
    assert "HTTPS" in message
    assert "ALLOWED_HOSTS" in message


def test_valid_production_runtime_configuration_passes() -> None:
    settings = Settings(
        environment="production",
        database_url="postgresql+psycopg://app:secret@db/recovery",
        migration_database_url="postgresql+psycopg://owner:secret@db/recovery",
        clerk_issuer="https://clerk.example.com",
        clerk_audience="auvora-recovery",
        allowed_origins="https://recovery.example.com",
        allowed_hosts="api.recovery.example.com",
        allow_development_identity=False,
    )

    settings.validate_runtime()


def test_organizationless_token_is_a_client_identity() -> None:
    identity = _identity_from_claims({"sub": "user_1", "email": "maya@example.invalid"})

    assert identity.role == OrganizationRole.CLIENT
    assert identity.clerk_organization_id == ""
    assert identity.email == "maya@example.invalid"


def test_organizationless_token_ignores_metadata_role_claims() -> None:
    identity = _identity_from_claims({"sub": "user_1", "public_metadata": {"role": "owner"}})

    assert identity.role == OrganizationRole.CLIENT
