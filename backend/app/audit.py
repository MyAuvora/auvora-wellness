"""Audit-event recording for security-sensitive operations."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping

from sqlalchemy.orm import Session

from .dependencies import Principal
from .models import AuditEvent


def record_audit_event(
    session: Session,
    principal: Principal,
    *,
    action: str,
    entity_type: str,
    entity_id: str,
    detail: Mapping[str, object] | None = None,
) -> AuditEvent:
    event = AuditEvent(
        id=str(uuid.uuid4()),
        organization_id=principal.organization_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role.value,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        detail=json.dumps(detail or {}, sort_keys=True, default=str),
    )
    session.add(event)
    return event


def record_system_audit_event(
    session: Session,
    *,
    organization_id: str,
    actor: str,
    action: str,
    entity_type: str,
    entity_id: str,
    detail: Mapping[str, object] | None = None,
) -> AuditEvent:
    event = AuditEvent(
        id=str(uuid.uuid4()),
        organization_id=organization_id,
        actor_user_id=None,
        actor_role=actor,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        detail=json.dumps(detail or {}, sort_keys=True, default=str),
    )
    session.add(event)
    return event
