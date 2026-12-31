"""Request-scoped tenant context.

The active organization is stored in a context variable so that persistence,
authorization, and auditing all read the same value. Nothing falls back to a
default organization; a missing context is an error rather than a silent
cross-tenant read.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:  # pragma: no cover - typing only
    from sqlalchemy.orm import Session

_active_organization_id: ContextVar[str | None] = ContextVar(
    "auvora_active_organization_id", default=None
)
_active_session: ContextVar[Optional["Session"]] = ContextVar("auvora_active_session", default=None)


class MissingTenantContextError(RuntimeError):
    """Raised when tenant-scoped work is attempted without an organization."""


def get_active_organization_id() -> str | None:
    return _active_organization_id.get()


def require_active_organization_id() -> str:
    organization_id = _active_organization_id.get()
    if not organization_id:
        raise MissingTenantContextError("No active organization in this request context")
    return organization_id


def get_current_session() -> Optional["Session"]:
    return _active_session.get()


def set_active_organization_id(organization_id: str) -> Token[str | None]:
    if not organization_id:
        raise ValueError("organization_id is required")
    return _active_organization_id.set(organization_id)


def reset_active_organization_id(token: Token[str | None]) -> None:
    _active_organization_id.reset(token)


@contextmanager
def tenant_context(organization_id: str, session: Optional["Session"] = None) -> Iterator[None]:
    organization_token = set_active_organization_id(organization_id)
    session_token = _active_session.set(session)
    try:
        yield
    finally:
        _active_session.reset(session_token)
        _active_organization_id.reset(organization_token)
