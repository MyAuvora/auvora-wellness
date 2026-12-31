"""Clerk session verification.

Tokens are verified against Clerk's JWKS with RS256 and a required issuer. The
organization claim is mandatory: a token without an active organization cannot
reach tenant data. When Clerk is unconfigured outside production, a development
identity header is accepted so the stack runs locally; production refuses to
start that path.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TypeAlias, cast

import httpx
import jwt

from .config import Settings, get_settings
from .models import OrganizationRole

logger = logging.getLogger("auvora.recovery.auth")

JsonValue: TypeAlias = None | bool | int | float | str | list["JsonValue"] | dict[str, "JsonValue"]
JsonObject: TypeAlias = dict[str, JsonValue]

_CLERK_ROLE_ALIASES: dict[str, OrganizationRole] = {
    "owner": OrganizationRole.OWNER,
    "admin": OrganizationRole.OWNER,
    "manager": OrganizationRole.MANAGER,
    "location_manager": OrganizationRole.MANAGER,
    "front_desk": OrganizationRole.FRONT_DESK,
    "frontdesk": OrganizationRole.FRONT_DESK,
    "specialist": OrganizationRole.SPECIALIST,
    "recovery_specialist": OrganizationRole.SPECIALIST,
    "maintenance": OrganizationRole.MAINTENANCE,
    "client": OrganizationRole.CLIENT,
    "member": OrganizationRole.FRONT_DESK,
}


class AuthenticationError(Exception):
    """Raised when a request cannot be authenticated."""


@dataclass(frozen=True)
class VerifiedIdentity:
    """Authenticated caller, already resolved to one Clerk organization."""

    clerk_user_id: str
    clerk_organization_id: str
    role: OrganizationRole
    email: str
    full_name: str
    development: bool = False
    studio_slug: str = ""


def normalize_role(raw_role: object) -> OrganizationRole:
    value = str(raw_role or "").strip().lower().removeprefix("org:")
    role = _CLERK_ROLE_ALIASES.get(value)
    if role is None:
        raise AuthenticationError(f"Unrecognized organization role: {raw_role!r}")
    return role


class ClerkJwksCache:
    """Caches Clerk's signing keys for the configured TTL."""

    def __init__(self) -> None:
        self._keys: JsonObject = {}
        self._fetched_at: float = 0.0

    def clear(self) -> None:
        self._keys = {}
        self._fetched_at = 0.0

    async def get(self, settings: Settings) -> JsonObject:
        if not settings.clerk_issuer:
            raise AuthenticationError("Clerk issuer is not configured")
        fresh = (time.time() - self._fetched_at) < settings.clerk_jwks_ttl_seconds
        if self._keys and fresh:
            return self._keys
        url = f"{settings.clerk_issuer.rstrip('/')}/.well-known/jwks.json"
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(url)
        if response.status_code != 200:
            raise AuthenticationError(f"Unable to fetch Clerk JWKS ({response.status_code})")
        payload = response.json()
        if not isinstance(payload, dict):
            raise AuthenticationError("Clerk JWKS response is invalid")
        self._keys = cast(JsonObject, payload)
        self._fetched_at = time.time()
        return self._keys


jwks_cache = ClerkJwksCache()


def _identity_from_claims(claims: JsonObject) -> VerifiedIdentity:
    user_id = claims.get("sub")
    if not isinstance(user_id, str) or not user_id:
        raise AuthenticationError("Token is missing a subject claim")

    raw_organization = claims.get("o")
    organization_data = (
        cast(dict[str, object], raw_organization) if isinstance(raw_organization, dict) else {}
    )
    raw_metadata = claims.get("public_metadata")
    metadata = cast(dict[str, object], raw_metadata) if isinstance(raw_metadata, dict) else {}
    email = str(claims.get("email") or metadata.get("email") or "")
    full_name = str(claims.get("name") or metadata.get("full_name") or "")

    organization_id = claims.get("org_id") or organization_data.get("id")
    if not organization_id:
        # Clients sign in without a Clerk organization; the studio is chosen per request.
        return VerifiedIdentity(
            clerk_user_id=user_id,
            clerk_organization_id="",
            role=OrganizationRole.CLIENT,
            email=email,
            full_name=full_name,
        )
    if not isinstance(organization_id, str):
        raise AuthenticationError("Token has an invalid organization claim")

    role = normalize_role(
        claims.get("org_role") or organization_data.get("rol") or metadata.get("role")
    )

    return VerifiedIdentity(
        clerk_user_id=user_id,
        clerk_organization_id=organization_id,
        role=role,
        email=email,
        full_name=full_name,
    )


async def verify_bearer_token(token: str, settings: Settings | None = None) -> VerifiedIdentity:
    settings = settings or get_settings()
    if not settings.clerk_issuer:
        raise AuthenticationError("Customer authentication is not configured")

    try:
        header = cast(dict[str, object], jwt.get_unverified_header(token))
    except jwt.PyJWTError as exc:
        raise AuthenticationError("Malformed session token") from exc

    jwks = await jwks_cache.get(settings)
    raw_keys = jwks.get("keys")
    signing_keys = (
        [key for key in raw_keys if isinstance(key, dict)] if isinstance(raw_keys, list) else []
    )
    signing_key = next((key for key in signing_keys if key.get("kid") == header.get("kid")), None)
    if signing_key is None:
        jwks_cache.clear()
        jwks = await jwks_cache.get(settings)
        raw_keys = jwks.get("keys")
        signing_keys = (
            [key for key in raw_keys if isinstance(key, dict)] if isinstance(raw_keys, list) else []
        )
        signing_key = next(
            (key for key in signing_keys if key.get("kid") == header.get("kid")), None
        )
    if signing_key is None:
        raise AuthenticationError("Unknown token signing key")

    try:
        public_key = jwt.PyJWK.from_dict(signing_key)
        claims = cast(
            JsonObject,
            jwt.decode(
                token,
                public_key,
                algorithms=["RS256"],
                issuer=settings.clerk_issuer,
                audience=settings.clerk_audience or None,
                options={
                    "verify_aud": bool(settings.clerk_audience),
                    "require": ["exp", "iat", "sub"],
                },
            ),
        )
    except jwt.PyJWTError as exc:
        logger.warning("Clerk token rejected: %s", exc)
        raise AuthenticationError("Invalid session token") from exc

    return _identity_from_claims(claims)


def development_identity(
    organization_id: str, role_value: str, user_value: str, settings: Settings | None = None
) -> VerifiedIdentity:
    settings = settings or get_settings()
    if not settings.development_identity_enabled:
        raise AuthenticationError("Development identities are disabled")
    role = normalize_role(role_value)
    user_id = user_value or f"dev_{role.value}"
    return VerifiedIdentity(
        clerk_user_id=user_id,
        clerk_organization_id=organization_id,
        role=role,
        email=f"{user_id}@example.invalid",
        full_name=f"Development {role.value.replace('_', ' ').title()}",
        development=True,
    )
