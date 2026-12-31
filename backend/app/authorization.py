"""Server-side role and permission model.

Authorization denies by default: a permission must be granted explicitly to a
role, and every protected route declares the permission it requires. Hiding a
control in the UI is never treated as an access control.
"""

from __future__ import annotations

from enum import Enum

from .models import OrganizationRole


class Permission(str, Enum):
    ORGANIZATION_READ = "organization:read"
    ORGANIZATION_MANAGE = "organization:manage"
    LOCATION_READ = "location:read"
    LOCATION_MANAGE = "location:manage"
    STAFF_READ = "staff:read"
    STAFF_MANAGE = "staff:manage"
    CATALOG_READ = "catalog:read"
    CATALOG_MANAGE = "catalog:manage"
    RESOURCE_READ = "resource:read"
    RESOURCE_MANAGE = "resource:manage"
    RESOURCE_OPERATE = "resource:operate"
    CLIENT_READ = "client:read"
    CLIENT_MANAGE = "client:manage"
    FORM_READ = "form:read"
    FORM_MANAGE = "form:manage"
    FORM_SUBMIT = "form:submit"
    SAFETY_READ = "safety:read"
    SAFETY_MANAGE = "safety:manage"
    COMMERCE_READ = "commerce:read"
    COMMERCE_MANAGE = "commerce:manage"
    COMMERCE_SELL = "commerce:sell"
    PAYMENT_REFUND = "payment:refund"
    CREDIT_ADJUST = "credit:adjust"
    APPOINTMENT_READ = "appointment:read"
    APPOINTMENT_MANAGE = "appointment:manage"
    APPOINTMENT_SERVICE = "appointment:service"
    COMMUNICATION_READ = "communication:read"
    COMMUNICATION_SEND = "communication:send"
    COMMUNICATION_MANAGE = "communication:manage"
    REPORT_READ = "report:read"
    AUDIT_READ = "audit:read"
    CLIENT_PORTAL = "client:portal"


_OWNER_PERMISSIONS: frozenset[Permission] = frozenset(Permission)

_MANAGER_PERMISSIONS: frozenset[Permission] = frozenset(
    {
        Permission.ORGANIZATION_READ,
        Permission.LOCATION_READ,
        Permission.LOCATION_MANAGE,
        Permission.STAFF_READ,
        Permission.STAFF_MANAGE,
        Permission.CATALOG_READ,
        Permission.CATALOG_MANAGE,
        Permission.RESOURCE_READ,
        Permission.RESOURCE_MANAGE,
        Permission.RESOURCE_OPERATE,
        Permission.CLIENT_READ,
        Permission.CLIENT_MANAGE,
        Permission.FORM_READ,
        Permission.FORM_MANAGE,
        Permission.FORM_SUBMIT,
        Permission.SAFETY_READ,
        Permission.SAFETY_MANAGE,
        Permission.COMMERCE_READ,
        Permission.COMMERCE_MANAGE,
        Permission.COMMERCE_SELL,
        Permission.PAYMENT_REFUND,
        Permission.CREDIT_ADJUST,
        Permission.APPOINTMENT_READ,
        Permission.APPOINTMENT_MANAGE,
        Permission.APPOINTMENT_SERVICE,
        Permission.COMMUNICATION_READ,
        Permission.COMMUNICATION_SEND,
        Permission.COMMUNICATION_MANAGE,
        Permission.REPORT_READ,
    }
)

_FRONT_DESK_PERMISSIONS: frozenset[Permission] = frozenset(
    {
        Permission.ORGANIZATION_READ,
        Permission.LOCATION_READ,
        Permission.STAFF_READ,
        Permission.CATALOG_READ,
        Permission.RESOURCE_READ,
        Permission.RESOURCE_OPERATE,
        Permission.CLIENT_READ,
        Permission.CLIENT_MANAGE,
        Permission.FORM_READ,
        Permission.FORM_SUBMIT,
        Permission.SAFETY_READ,
        Permission.SAFETY_MANAGE,
        Permission.COMMERCE_READ,
        Permission.COMMERCE_SELL,
        Permission.APPOINTMENT_READ,
        Permission.APPOINTMENT_MANAGE,
        Permission.COMMUNICATION_READ,
        Permission.COMMUNICATION_SEND,
    }
)

_SPECIALIST_PERMISSIONS: frozenset[Permission] = frozenset(
    {
        Permission.ORGANIZATION_READ,
        Permission.LOCATION_READ,
        Permission.CATALOG_READ,
        Permission.RESOURCE_READ,
        Permission.RESOURCE_OPERATE,
        Permission.CLIENT_READ,
        Permission.FORM_READ,
        Permission.SAFETY_READ,
        Permission.COMMERCE_READ,
        Permission.APPOINTMENT_READ,
        Permission.APPOINTMENT_SERVICE,
        Permission.COMMUNICATION_READ,
        Permission.COMMUNICATION_SEND,
    }
)

_MAINTENANCE_PERMISSIONS: frozenset[Permission] = frozenset(
    {
        Permission.ORGANIZATION_READ,
        Permission.LOCATION_READ,
        Permission.RESOURCE_READ,
        Permission.RESOURCE_MANAGE,
        Permission.RESOURCE_OPERATE,
        Permission.APPOINTMENT_READ,
    }
)

_CLIENT_PERMISSIONS: frozenset[Permission] = frozenset(
    {
        Permission.ORGANIZATION_READ,
        Permission.CATALOG_READ,
        Permission.CLIENT_PORTAL,
    }
)

ROLE_PERMISSIONS: dict[OrganizationRole, frozenset[Permission]] = {
    OrganizationRole.OWNER: _OWNER_PERMISSIONS,
    OrganizationRole.MANAGER: _MANAGER_PERMISSIONS,
    OrganizationRole.FRONT_DESK: _FRONT_DESK_PERMISSIONS,
    OrganizationRole.SPECIALIST: _SPECIALIST_PERMISSIONS,
    OrganizationRole.MAINTENANCE: _MAINTENANCE_PERMISSIONS,
    OrganizationRole.CLIENT: _CLIENT_PERMISSIONS,
}

ORGANIZATION_WIDE_ROLES: frozenset[OrganizationRole] = frozenset({OrganizationRole.OWNER})


def permissions_for(role: OrganizationRole) -> frozenset[Permission]:
    return ROLE_PERMISSIONS.get(role, frozenset())


def role_has_permission(role: OrganizationRole, permission: Permission) -> bool:
    return permission in permissions_for(role)


def role_sees_all_locations(role: OrganizationRole) -> bool:
    """Only owners read across every location without an explicit assignment."""
    return role in ORGANIZATION_WIDE_ROLES
