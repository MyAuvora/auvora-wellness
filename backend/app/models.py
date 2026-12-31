"""Database models for the Auvora Wellness CRM production foundation.

Two ownership rules hold everywhere:

* Every tenant-owned row carries ``organization_id``.
* Every location-owned row carries both ``organization_id`` and ``location_id``.

The rules are enforced by NOT NULL columns, composite foreign keys, and
PostgreSQL row-level security, not by application convention alone.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timezone
from enum import Enum

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    Time,
    UniqueConstraint,
    text,
)
from sqlalchemy import (
    Enum as SAEnum,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, deferred, mapped_column, relationship


class Base(DeclarativeBase):
    """Declarative base for all Auvora Wellness models."""


def generate_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:20]}"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TenantBase(Base):
    """Mixin base for organization-owned rows."""

    __abstract__ = True

    organization_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False, index=True
    )


class OrganizationRole(str, Enum):
    OWNER = "owner"
    MANAGER = "manager"
    FRONT_DESK = "front_desk"
    SPECIALIST = "specialist"
    MAINTENANCE = "maintenance"
    CLIENT = "client"


class ResourceKind(str, Enum):
    ROOM = "room"
    EQUIPMENT = "equipment"
    STATION = "station"


class ResourceStatus(str, Enum):
    AVAILABLE = "available"
    MAINTENANCE = "maintenance"
    OUT_OF_SERVICE = "out_of_service"


class ResourceTaskType(str, Enum):
    TURNAROUND = "turnaround"
    CLEANING = "cleaning"
    SANITATION = "sanitation"
    CHEMISTRY = "chemistry"
    INSPECTION = "inspection"
    MAINTENANCE = "maintenance"
    REPAIR = "repair"


class ResourceTaskStatus(str, Enum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELED = "canceled"


class ResourceTaskPriority(str, Enum):
    ROUTINE = "routine"
    HIGH = "high"
    CRITICAL = "critical"


class ClientStatus(str, Enum):
    ACTIVE = "active"
    INACTIVE = "inactive"
    ARCHIVED = "archived"


class FormKind(str, Enum):
    LIABILITY_WAIVER = "liability_waiver"
    READINESS = "readiness"
    SAFETY_SCREENING = "safety_screening"
    PURCHASE_AGREEMENT = "purchase_agreement"


class FormSubmissionStatus(str, Enum):
    COMPLETE = "complete"
    REVIEW_REQUIRED = "review_required"
    APPROVED = "approved"
    REJECTED = "rejected"


class SafetyFlagSeverity(str, Enum):
    WARNING = "warning"
    BLOCK = "block"


class BillingInterval(str, Enum):
    MONTHLY = "monthly"
    ANNUAL = "annual"


class ClientMembershipStatus(str, Enum):
    PENDING = "pending"
    ACTIVE = "active"
    PAUSED = "paused"
    PAST_DUE = "past_due"
    CANCELED = "canceled"
    EXPIRED = "expired"


class CreditEntryType(str, Enum):
    MEMBERSHIP_GRANT = "membership_grant"
    PACKAGE_GRANT = "package_grant"
    REDEMPTION = "redemption"
    REVERSAL = "reversal"
    EXPIRATION = "expiration"
    ADJUSTMENT = "adjustment"


class InvoiceItemType(str, Enum):
    MEMBERSHIP = "membership"
    PACKAGE = "package"
    PRODUCT = "product"


class ProductCategory(str, Enum):
    RETAIL = "retail"
    ADD_ON = "add_on"
    SESSION = "session"


class InvoiceStatus(str, Enum):
    OPEN = "open"
    PAID = "paid"
    PAYMENT_FAILED = "payment_failed"
    VOID = "void"
    PARTIALLY_REFUNDED = "partially_refunded"
    REFUNDED = "refunded"


class PaymentProvider(str, Enum):
    STRIPE = "stripe"
    CASH = "cash"
    EXTERNAL = "external"


class PaymentStatus(str, Enum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELED = "canceled"


class RefundStatus(str, Enum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class FinancialEventSubject(str, Enum):
    INVOICE = "invoice"
    PAYMENT = "payment"
    REFUND = "refund"


class AppointmentStatus(str, Enum):
    DRAFT = "draft"
    HELD = "held"
    CONFIRMED = "confirmed"
    CHECKED_IN = "checked_in"
    READY = "ready"
    IN_SERVICE = "in_service"
    TURNAROUND_REQUIRED = "turnaround_required"
    COMPLETED = "completed"
    CANCELED = "canceled"
    LATE_CANCELED = "late_canceled"
    NO_SHOW = "no_show"


class CommunicationChannel(str, Enum):
    EMAIL = "email"
    SMS = "sms"


class CommunicationDirection(str, Enum):
    INBOUND = "inbound"
    OUTBOUND = "outbound"


class CommunicationKind(str, Enum):
    MANUAL = "manual"
    APPOINTMENT_CONFIRMATION = "appointment_confirmation"
    APPOINTMENT_REMINDER = "appointment_reminder"
    APPOINTMENT_CANCELLATION = "appointment_cancellation"
    INTAKE_REMINDER = "intake_reminder"
    POST_VISIT = "post_visit"
    CREDIT_ALERT = "credit_alert"
    RECEIPT = "receipt"


class CommunicationStatus(str, Enum):
    DRAFT = "draft"
    QUEUED = "queued"
    SENT = "sent"
    DELIVERED = "delivered"
    FAILED = "failed"
    CANCELED = "canceled"


TERMINAL_APPOINTMENT_STATUSES = frozenset(
    {
        AppointmentStatus.COMPLETED,
        AppointmentStatus.CANCELED,
        AppointmentStatus.LATE_CANCELED,
        AppointmentStatus.NO_SHOW,
    }
)

BLOCKING_APPOINTMENT_STATUSES = frozenset(
    {
        AppointmentStatus.HELD,
        AppointmentStatus.CONFIRMED,
        AppointmentStatus.CHECKED_IN,
        AppointmentStatus.READY,
        AppointmentStatus.IN_SERVICE,
        AppointmentStatus.TURNAROUND_REQUIRED,
    }
)


class Organization(Base):
    """A customer business. The tenant boundary for all other data."""

    __tablename__ = "organizations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    clerk_organization_id: Mapped[str | None] = mapped_column(String(120), unique=True)
    created_by_clerk_user_id: Mapped[str | None] = mapped_column(String(120), index=True)
    stripe_account_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    stripe_charges_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    descriptor: Mapped[str] = mapped_column(
        String(200), nullable=False, default="Spa & Recovery Studio Management"
    )
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="America/New_York")
    primary_color: Mapped[str] = mapped_column(String(16), nullable=False, default="#0F4C5C")
    accent_color: Mapped[str] = mapped_column(String(16), nullable=False, default="#C9A961")
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    locations: Mapped[list[Location]] = relationship(back_populates="organization")


class Location(TenantBase):
    """A physical studio. Staff, services, and resources belong to a location."""

    __tablename__ = "locations"
    __table_args__ = (
        UniqueConstraint("organization_id", "slug", name="uq_locations_organization_slug"),
        UniqueConstraint("organization_id", "id", name="uq_locations_organization_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="America/New_York")
    address_line1: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    address_line2: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    city: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    region: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    postal_code: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    phone: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    sales_tax_rate_bps: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    organization: Mapped[Organization] = relationship(back_populates="locations")


class LocationHours(TenantBase):
    """Operating hours per weekday. Booking windows intersect with these hours."""

    __tablename__ = "location_hours"
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "location_id", "day_of_week", name="uq_location_hours_day"
        ),
        CheckConstraint("day_of_week BETWEEN 0 AND 6", name="ck_location_hours_day_range"),
        ForeignKeyConstraint(
            ["organization_id", "location_id"],
            ["locations.organization_id", "locations.id"],
            name="fk_location_hours_location",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    location_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    day_of_week: Mapped[int] = mapped_column(Integer, nullable=False)
    closed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    opens_at: Mapped[time] = mapped_column(Time, nullable=False, default=time(8, 0))
    closes_at: Mapped[time] = mapped_column(Time, nullable=False, default=time(20, 0))


class UserAccount(Base):
    """A person who signs in. Identity is owned by Clerk; this row is the local mirror."""

    __tablename__ = "user_accounts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    clerk_user_id: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class OrganizationMembership(TenantBase):
    """Grants a user a role inside one organization."""

    __tablename__ = "organization_memberships"
    __table_args__ = (
        UniqueConstraint("organization_id", "user_id", name="uq_membership_organization_user"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[OrganizationRole] = mapped_column(
        SAEnum(OrganizationRole, name="organization_role"), nullable=False
    )
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class StaffProfile(TenantBase):
    """Operational profile for a member of staff, scoped to one location."""

    __tablename__ = "staff_profiles"
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "location_id", "user_id", name="uq_staff_profile_location_user"
        ),
        ForeignKeyConstraint(
            ["organization_id", "location_id"],
            ["locations.organization_id", "locations.id"],
            name="fk_staff_profiles_location",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    location_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class StaffPayRate(TenantBase):
    """How a team member is paid: hourly for session time, per session, and commission."""

    __tablename__ = "staff_pay_rates"
    __table_args__ = (
        UniqueConstraint("organization_id", "user_id", name="uq_staff_pay_rates_user"),
        CheckConstraint(
            "hourly_rate_cents >= 0 AND session_rate_cents >= 0 "
            "AND commission_bps BETWEEN 0 AND 10000",
            name="ck_staff_pay_rates_valid",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False
    )
    hourly_rate_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    session_rate_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    commission_bps: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_by_user_id: Mapped[str | None] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class StaffInvitation(TenantBase):
    """A pending staff invite; access is provisioned when the invitee first signs in."""

    __tablename__ = "staff_invitations"
    __table_args__ = (
        UniqueConstraint("organization_id", "email", name="uq_staff_invitations_email"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    location_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    clerk_invitation_id: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    invited_by_user_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Modality(TenantBase):
    """A recovery modality such as float, sauna, cold plunge, or compression."""

    __tablename__ = "modalities"
    __table_args__ = (
        UniqueConstraint("organization_id", "key", name="uq_modalities_key"),
        UniqueConstraint("organization_id", "id", name="uq_modalities_organization_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    accent_color: Mapped[str] = mapped_column(String(16), nullable=False, default="#176B7D")
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class Service(TenantBase):
    """A bookable session. Buffers model cleaning, filtration, and cooldown time."""

    __tablename__ = "services"
    __table_args__ = (
        UniqueConstraint("organization_id", "location_id", "name", name="uq_services_name"),
        UniqueConstraint("organization_id", "id", name="uq_services_organization_id"),
        CheckConstraint("duration_minutes > 0", name="ck_services_duration_positive"),
        CheckConstraint("setup_buffer_minutes >= 0", name="ck_services_setup_buffer"),
        CheckConstraint("turnaround_buffer_minutes >= 0", name="ck_services_turnaround_buffer"),
        CheckConstraint("price_cents >= 0", name="ck_services_price_non_negative"),
        ForeignKeyConstraint(
            ["organization_id", "location_id"],
            ["locations.organization_id", "locations.id"],
            name="fk_services_location",
        ),
        ForeignKeyConstraint(
            ["organization_id", "modality_id"],
            ["modalities.organization_id", "modalities.id"],
            name="fk_services_modality",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    location_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    modality_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    duration_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    setup_buffer_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    turnaround_buffer_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    price_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    requires_staff: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    @property
    def total_block_minutes(self) -> int:
        """Wall-clock minutes a resource is unavailable for one booking."""
        return self.setup_buffer_minutes + self.duration_minutes + self.turnaround_buffer_minutes


class Resource(TenantBase):
    """A bookable room, device, or station."""

    __tablename__ = "resources"
    __table_args__ = (
        UniqueConstraint("organization_id", "location_id", "name", name="uq_resources_name"),
        UniqueConstraint("organization_id", "id", name="uq_resources_organization_id"),
        CheckConstraint("capacity > 0", name="ck_resources_capacity_positive"),
        ForeignKeyConstraint(
            ["organization_id", "location_id"],
            ["locations.organization_id", "locations.id"],
            name="fk_resources_location",
        ),
        ForeignKeyConstraint(
            ["organization_id", "modality_id"],
            ["modalities.organization_id", "modalities.id"],
            name="fk_resources_modality",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    location_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    modality_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[ResourceKind] = mapped_column(
        SAEnum(ResourceKind, name="resource_kind"), nullable=False, default=ResourceKind.ROOM
    )
    status: Mapped[ResourceStatus] = mapped_column(
        SAEnum(ResourceStatus, name="resource_status"),
        nullable=False,
        default=ResourceStatus.AVAILABLE,
    )
    capacity: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")


class ResourceOperationTask(TenantBase):
    """Sanitation, inspection, reading, maintenance, or repair work for one resource."""

    __tablename__ = "resource_operation_tasks"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "appointment_id",
            "resource_id",
            "task_type",
            name="uq_resource_tasks_appointment_type",
        ),
        Index(
            "ix_resource_tasks_queue",
            "organization_id",
            "status",
            "due_at",
        ),
        CheckConstraint(
            "acceptable_min IS NULL OR acceptable_max IS NULL OR acceptable_min <= acceptable_max",
            name="ck_resource_tasks_acceptable_range",
        ),
        ForeignKeyConstraint(
            ["organization_id", "location_id"],
            ["locations.organization_id", "locations.id"],
            name="fk_resource_tasks_location",
        ),
        ForeignKeyConstraint(
            ["organization_id", "resource_id"],
            ["resources.organization_id", "resources.id"],
            name="fk_resource_tasks_resource",
        ),
        ForeignKeyConstraint(
            ["organization_id", "appointment_id"],
            ["appointments.organization_id", "appointments.id"],
            name="fk_resource_tasks_appointment",
            ondelete="CASCADE",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    location_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    resource_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    appointment_id: Mapped[str | None] = mapped_column(String(64), index=True)
    task_type: Mapped[ResourceTaskType] = mapped_column(
        SAEnum(ResourceTaskType, name="resource_task_type"), nullable=False
    )
    status: Mapped[ResourceTaskStatus] = mapped_column(
        SAEnum(ResourceTaskStatus, name="resource_task_status"),
        nullable=False,
        default=ResourceTaskStatus.OPEN,
    )
    priority: Mapped[ResourceTaskPriority] = mapped_column(
        SAEnum(ResourceTaskPriority, name="resource_task_priority"),
        nullable=False,
        default=ResourceTaskPriority.ROUTINE,
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    instructions: Mapped[str] = mapped_column(Text, nullable=False, default="")
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    blocks_booking: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    measurement_label: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    measurement_unit: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    acceptable_min: Mapped[float | None] = mapped_column(Float)
    acceptable_max: Mapped[float | None] = mapped_column(Float)
    measurement_value: Mapped[float | None] = mapped_column(Float)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completion_notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_by_user_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("user_accounts.id", ondelete="SET NULL")
    )
    completed_by_user_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("user_accounts.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class ServiceResource(TenantBase):
    """Capability matching: which resources can deliver which service."""

    __tablename__ = "service_resources"
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "service_id", "resource_id", name="uq_service_resources_pair"
        ),
        ForeignKeyConstraint(
            ["organization_id", "service_id"],
            ["services.organization_id", "services.id"],
            name="fk_service_resources_service",
        ),
        ForeignKeyConstraint(
            ["organization_id", "resource_id"],
            ["resources.organization_id", "resources.id"],
            name="fk_service_resources_resource",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    service_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    resource_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)


class Client(TenantBase):
    """A studio client. Shared across the organization's locations."""

    __tablename__ = "clients"
    __table_args__ = (
        Index("ix_clients_organization_last_name", "organization_id", "last_name"),
        UniqueConstraint("organization_id", "email", name="uq_clients_organization_email"),
        UniqueConstraint(
            "organization_id", "stripe_customer_id", name="uq_clients_stripe_customer"
        ),
        UniqueConstraint("organization_id", "id", name="uq_clients_organization_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    first_name: Mapped[str] = mapped_column(String(120), nullable=False)
    last_name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    stripe_customer_id: Mapped[str | None] = mapped_column(String(200), index=True)
    phone: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    postal_code: Mapped[str] = mapped_column(String(20), nullable=False, default="", index=True)
    city: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    date_of_birth: Mapped[date | None] = mapped_column(Date)
    status: Mapped[ClientStatus] = mapped_column(
        SAEnum(ClientStatus, name="client_status"), nullable=False, default=ClientStatus.ACTIVE
    )
    home_location_id: Mapped[str | None] = mapped_column(String(64), index=True)
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()


class Lead(TenantBase):
    """A prospect who has not yet become a client."""

    __tablename__ = "leads"
    __table_args__ = (Index("ix_leads_organization_stage", "organization_id", "stage"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    first_name: Mapped[str] = mapped_column(String(120), nullable=False)
    last_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    email: Mapped[str] = mapped_column(String(320), nullable=False, default="")
    phone: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    postal_code: Mapped[str] = mapped_column(String(20), nullable=False, default="", index=True)
    city: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="walk_in")
    interest: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    location_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    stage: Mapped[str] = mapped_column(String(32), nullable=False, default="new")
    next_follow_up_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_contacted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    converted_client_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()


class ClientAccount(TenantBase):
    """Binds one authenticated user to one client record inside a tenant."""

    __tablename__ = "client_accounts"
    __table_args__ = (
        UniqueConstraint("organization_id", "client_id", name="uq_client_accounts_client"),
        UniqueConstraint("organization_id", "user_id", name="uq_client_accounts_user"),
        ForeignKeyConstraint(
            ["organization_id", "client_id"],
            ["clients.organization_id", "clients.id"],
            name="fk_client_accounts_client",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class MembershipPlan(TenantBase):
    """Recurring studio offer with a fixed credit grant."""

    __tablename__ = "membership_plans"
    __table_args__ = (
        UniqueConstraint("organization_id", "name", name="uq_membership_plans_name"),
        UniqueConstraint("organization_id", "id", name="uq_membership_plans_organization_id"),
        CheckConstraint("price_cents >= 0", name="ck_membership_plans_price_non_negative"),
        CheckConstraint("included_credits >= 0", name="ck_membership_plans_credits_non_negative"),
        ForeignKeyConstraint(
            ["organization_id", "modality_id"],
            ["modalities.organization_id", "modalities.id"],
            name="fk_membership_plans_modality",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    modality_id: Mapped[str | None] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    price_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    billing_interval: Mapped[BillingInterval] = mapped_column(
        SAEnum(BillingInterval, name="billing_interval"), nullable=False
    )
    included_credits: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class ClientMembership(TenantBase):
    """One client's enrollment in a recurring membership plan."""

    __tablename__ = "client_memberships"
    __table_args__ = (
        Index("ix_client_memberships_client_status", "organization_id", "client_id", "status"),
        UniqueConstraint("organization_id", "id", name="uq_client_memberships_organization_id"),
        ForeignKeyConstraint(
            ["organization_id", "client_id"],
            ["clients.organization_id", "clients.id"],
            name="fk_client_memberships_client",
        ),
        ForeignKeyConstraint(
            ["organization_id", "plan_id"],
            ["membership_plans.organization_id", "membership_plans.id"],
            name="fk_client_memberships_plan",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    plan_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[ClientMembershipStatus] = mapped_column(
        SAEnum(ClientMembershipStatus, name="client_membership_status"), nullable=False
    )
    starts_on: Mapped[date] = mapped_column(Date, nullable=False)
    renews_on: Mapped[date | None] = mapped_column(Date)
    ends_on: Mapped[date | None] = mapped_column(Date)
    status_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class PackageOffer(TenantBase):
    """Prepaid fixed-credit offer that can be issued to clients."""

    __tablename__ = "package_offers"
    __table_args__ = (
        UniqueConstraint("organization_id", "name", name="uq_package_offers_name"),
        UniqueConstraint("organization_id", "id", name="uq_package_offers_organization_id"),
        CheckConstraint("price_cents >= 0", name="ck_package_offers_price_non_negative"),
        CheckConstraint("included_credits > 0", name="ck_package_offers_credits_positive"),
        CheckConstraint("valid_for_days > 0", name="ck_package_offers_validity_positive"),
        ForeignKeyConstraint(
            ["organization_id", "modality_id"],
            ["modalities.organization_id", "modalities.id"],
            name="fk_package_offers_modality",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    modality_id: Mapped[str | None] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    price_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    included_credits: Mapped[int] = mapped_column(Integer, nullable=False)
    valid_for_days: Mapped[int] = mapped_column(Integer, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class ProductOffer(TenantBase):
    """Anything sold at the desk that is not a membership or package."""

    __tablename__ = "product_offers"
    __table_args__ = (
        UniqueConstraint("organization_id", "name", name="uq_product_offers_name"),
        UniqueConstraint("organization_id", "id", name="uq_product_offers_organization_id"),
        CheckConstraint("price_cents >= 0", name="ck_product_offers_price_non_negative"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    category: Mapped[ProductCategory] = mapped_column(
        SAEnum(ProductCategory, name="product_category"), nullable=False
    )
    price_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    taxable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class ClientPackage(TenantBase):
    """Immutable record of a package issued to a client."""

    __tablename__ = "client_packages"
    __table_args__ = (
        Index("ix_client_packages_client_expires", "organization_id", "client_id", "expires_at"),
        UniqueConstraint("organization_id", "id", name="uq_client_packages_organization_id"),
        CheckConstraint("credits_granted > 0", name="ck_client_packages_credits_positive"),
        ForeignKeyConstraint(
            ["organization_id", "client_id"],
            ["clients.organization_id", "clients.id"],
            name="fk_client_packages_client",
        ),
        ForeignKeyConstraint(
            ["organization_id", "package_offer_id"],
            ["package_offers.organization_id", "package_offers.id"],
            name="fk_client_packages_offer",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    package_offer_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    credits_granted: Mapped[int] = mapped_column(Integer, nullable=False)
    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")


class CreditLedgerEntry(TenantBase):
    """Append-only credit movement; balances are always derived from this ledger."""

    __tablename__ = "credit_ledger_entries"
    __table_args__ = (
        Index("ix_credit_ledger_client_created", "organization_id", "client_id", "created_at"),
        CheckConstraint("amount != 0", name="ck_credit_ledger_amount_non_zero"),
        UniqueConstraint("organization_id", "reference_key", name="uq_credit_ledger_reference"),
        ForeignKeyConstraint(
            ["organization_id", "client_id"],
            ["clients.organization_id", "clients.id"],
            name="fk_credit_ledger_client",
        ),
        ForeignKeyConstraint(
            ["organization_id", "modality_id"],
            ["modalities.organization_id", "modalities.id"],
            name="fk_credit_ledger_modality",
        ),
        ForeignKeyConstraint(
            ["organization_id", "membership_id"],
            ["client_memberships.organization_id", "client_memberships.id"],
            name="fk_credit_ledger_membership",
        ),
        ForeignKeyConstraint(
            ["organization_id", "client_package_id"],
            ["client_packages.organization_id", "client_packages.id"],
            name="fk_credit_ledger_package",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    modality_id: Mapped[str | None] = mapped_column(String(64), index=True)
    membership_id: Mapped[str | None] = mapped_column(String(64), index=True)
    client_package_id: Mapped[str | None] = mapped_column(String(64), index=True)
    entry_type: Mapped[CreditEntryType] = mapped_column(
        SAEnum(CreditEntryType, name="credit_entry_type"), nullable=False
    )
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    reference_key: Mapped[str] = mapped_column(String(160), nullable=False)
    actor_user_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class Invoice(TenantBase):
    """Authoritative amount due for one client purchase."""

    __tablename__ = "invoices"
    __table_args__ = (
        Index("ix_invoices_client_created", "organization_id", "client_id", "created_at"),
        Index("ix_invoices_status_created", "organization_id", "status", "created_at"),
        UniqueConstraint("organization_id", "id", name="uq_invoices_organization_id"),
        UniqueConstraint("organization_id", "number", name="uq_invoices_number"),
        UniqueConstraint("organization_id", "idempotency_key", name="uq_invoices_idempotency"),
        CheckConstraint("subtotal_cents >= 0", name="ck_invoices_subtotal_non_negative"),
        CheckConstraint("tax_cents >= 0", name="ck_invoices_tax_non_negative"),
        CheckConstraint("discount_cents >= 0", name="ck_invoices_discount_non_negative"),
        CheckConstraint(
            "discount_cents <= subtotal_cents", name="ck_invoices_discount_within_subtotal"
        ),
        CheckConstraint(
            "total_cents = subtotal_cents - discount_cents + tax_cents",
            name="ck_invoices_total_matches",
        ),
        CheckConstraint("amount_paid_cents >= 0", name="ck_invoices_paid_non_negative"),
        CheckConstraint("amount_paid_cents <= total_cents", name="ck_invoices_paid_not_excessive"),
        CheckConstraint("amount_refunded_cents >= 0", name="ck_invoices_refunded_non_negative"),
        CheckConstraint(
            "amount_refunded_cents <= amount_paid_cents", name="ck_invoices_refunded_not_excessive"
        ),
        ForeignKeyConstraint(
            ["organization_id", "client_id"],
            ["clients.organization_id", "clients.id"],
            name="fk_invoices_client",
        ),
        ForeignKeyConstraint(
            ["organization_id", "location_id"],
            ["locations.organization_id", "locations.id"],
            name="fk_invoices_location",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    number: Mapped[str] = mapped_column(String(40), nullable=False)
    client_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    location_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[InvoiceStatus] = mapped_column(
        SAEnum(InvoiceStatus, name="invoice_status"), nullable=False, default=InvoiceStatus.OPEN
    )
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="usd")
    subtotal_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    discount_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tax_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    amount_paid_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    amount_refunded_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_by_user_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class InvoiceLine(TenantBase):
    """Immutable invoice line with a snapshot of the sold offer."""

    __tablename__ = "invoice_lines"
    __table_args__ = (
        Index("ix_invoice_lines_invoice", "organization_id", "invoice_id"),
        UniqueConstraint("organization_id", "id", name="uq_invoice_lines_organization_id"),
        CheckConstraint("quantity > 0", name="ck_invoice_lines_quantity_positive"),
        CheckConstraint("unit_amount_cents >= 0", name="ck_invoice_lines_unit_non_negative"),
        CheckConstraint("included_credits >= 0", name="ck_invoice_lines_credits_non_negative"),
        CheckConstraint(
            "line_total_cents = quantity * unit_amount_cents", name="ck_invoice_lines_total_matches"
        ),
        CheckConstraint(
            "(item_type = 'MEMBERSHIP' AND membership_plan_id IS NOT NULL "
            "AND package_offer_id IS NULL AND billing_interval IS NOT NULL "
            "AND valid_for_days IS NULL) OR "
            "(item_type = 'PACKAGE' AND package_offer_id IS NOT NULL "
            "AND membership_plan_id IS NULL AND billing_interval IS NULL "
            "AND valid_for_days IS NOT NULL AND included_credits > 0) OR "
            "(item_type = 'PRODUCT' AND product_offer_id IS NOT NULL "
            "AND membership_plan_id IS NULL AND package_offer_id IS NULL "
            "AND billing_interval IS NULL AND valid_for_days IS NULL "
            "AND included_credits = 0)",
            name="ck_invoice_lines_offer_matches_type",
        ),
        ForeignKeyConstraint(
            ["organization_id", "invoice_id"],
            ["invoices.organization_id", "invoices.id"],
            name="fk_invoice_lines_invoice",
        ),
        ForeignKeyConstraint(
            ["organization_id", "membership_plan_id"],
            ["membership_plans.organization_id", "membership_plans.id"],
            name="fk_invoice_lines_membership_plan",
        ),
        ForeignKeyConstraint(
            ["organization_id", "package_offer_id"],
            ["package_offers.organization_id", "package_offers.id"],
            name="fk_invoice_lines_package_offer",
        ),
        ForeignKeyConstraint(
            ["organization_id", "product_offer_id"],
            ["product_offers.organization_id", "product_offers.id"],
            name="fk_invoice_lines_product_offer",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    invoice_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    item_type: Mapped[InvoiceItemType] = mapped_column(
        SAEnum(InvoiceItemType, name="invoice_item_type"), nullable=False
    )
    membership_plan_id: Mapped[str | None] = mapped_column(String(64), index=True)
    package_offer_id: Mapped[str | None] = mapped_column(String(64), index=True)
    product_offer_id: Mapped[str | None] = mapped_column(String(64), index=True)
    description: Mapped[str] = mapped_column(String(300), nullable=False)
    modality_id: Mapped[str | None] = mapped_column(String(64))
    included_credits: Mapped[int] = mapped_column(Integer, nullable=False)
    billing_interval: Mapped[str | None] = mapped_column(String(20))
    valid_for_days: Mapped[int | None] = mapped_column(Integer)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    unit_amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    line_total_cents: Mapped[int] = mapped_column(Integer, nullable=False)


class Payment(TenantBase):
    """One tender attempt against an invoice."""

    __tablename__ = "payments"
    __table_args__ = (
        Index("ix_payments_invoice_created", "organization_id", "invoice_id", "created_at"),
        UniqueConstraint("organization_id", "id", name="uq_payments_organization_id"),
        UniqueConstraint("organization_id", "idempotency_key", name="uq_payments_idempotency"),
        UniqueConstraint(
            "organization_id", "provider_payment_id", name="uq_payments_provider_payment"
        ),
        CheckConstraint("amount_cents > 0", name="ck_payments_amount_positive"),
        ForeignKeyConstraint(
            ["organization_id", "invoice_id"],
            ["invoices.organization_id", "invoices.id"],
            name="fk_payments_invoice",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    invoice_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    provider: Mapped[PaymentProvider] = mapped_column(
        SAEnum(PaymentProvider, name="payment_provider"), nullable=False
    )
    status: Mapped[PaymentStatus] = mapped_column(
        SAEnum(PaymentStatus, name="payment_status"), nullable=False
    )
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    provider_payment_id: Mapped[str | None] = mapped_column(String(200), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    failure_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    actor_user_id: Mapped[str | None] = mapped_column(String(64))
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class Refund(TenantBase):
    """A bounded refund against one successful payment."""

    __tablename__ = "refunds"
    __table_args__ = (
        Index("ix_refunds_payment_created", "organization_id", "payment_id", "created_at"),
        UniqueConstraint("organization_id", "id", name="uq_refunds_organization_id"),
        UniqueConstraint("organization_id", "idempotency_key", name="uq_refunds_idempotency"),
        UniqueConstraint(
            "organization_id", "provider_refund_id", name="uq_refunds_provider_refund"
        ),
        CheckConstraint("amount_cents > 0", name="ck_refunds_amount_positive"),
        ForeignKeyConstraint(
            ["organization_id", "invoice_id"],
            ["invoices.organization_id", "invoices.id"],
            name="fk_refunds_invoice",
        ),
        ForeignKeyConstraint(
            ["organization_id", "payment_id"],
            ["payments.organization_id", "payments.id"],
            name="fk_refunds_payment",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    invoice_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    payment_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[RefundStatus] = mapped_column(
        SAEnum(RefundStatus, name="refund_status"), nullable=False
    )
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    provider_refund_id: Mapped[str | None] = mapped_column(String(200), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    failure_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    actor_user_id: Mapped[str | None] = mapped_column(String(64))
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class FinancialEvent(TenantBase):
    """Append-only lifecycle history for invoices, payments, and refunds."""

    __tablename__ = "financial_events"
    __table_args__ = (
        Index("ix_financial_events_invoice_created", "organization_id", "invoice_id", "created_at"),
        UniqueConstraint("organization_id", "id", name="uq_financial_events_organization_id"),
        UniqueConstraint(
            "organization_id", "idempotency_key", name="uq_financial_events_idempotency"
        ),
        UniqueConstraint(
            "organization_id", "provider_event_id", name="uq_financial_events_provider_event"
        ),
        CheckConstraint(
            "(subject = 'INVOICE' AND payment_id IS NULL AND refund_id IS NULL) OR "
            "(subject = 'PAYMENT' AND payment_id IS NOT NULL AND refund_id IS NULL) OR "
            "(subject = 'REFUND' AND payment_id IS NULL AND refund_id IS NOT NULL)",
            name="ck_financial_events_subject_reference",
        ),
        ForeignKeyConstraint(
            ["organization_id", "invoice_id"],
            ["invoices.organization_id", "invoices.id"],
            name="fk_financial_events_invoice",
        ),
        ForeignKeyConstraint(
            ["organization_id", "payment_id"],
            ["payments.organization_id", "payments.id"],
            name="fk_financial_events_payment",
        ),
        ForeignKeyConstraint(
            ["organization_id", "refund_id"],
            ["refunds.organization_id", "refunds.id"],
            name="fk_financial_events_refund",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    invoice_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    payment_id: Mapped[str | None] = mapped_column(String(64), index=True)
    refund_id: Mapped[str | None] = mapped_column(String(64), index=True)
    subject: Mapped[FinancialEventSubject] = mapped_column(
        SAEnum(FinancialEventSubject, name="financial_event_subject"), nullable=False
    )
    event_type: Mapped[str] = mapped_column(String(80), nullable=False)
    provider_event_id: Mapped[str | None] = mapped_column(String(200), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")
    actor_user_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class FormTemplate(TenantBase):
    """Versioned waiver, readiness, or operational safety form."""

    __tablename__ = "form_templates"
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "name", "version", name="uq_form_templates_name_version"
        ),
        UniqueConstraint("organization_id", "id", name="uq_form_templates_organization_id"),
        CheckConstraint("version > 0", name="ck_form_templates_version_positive"),
        CheckConstraint(
            "valid_for_days IS NULL OR valid_for_days > 0",
            name="ck_form_templates_validity_positive",
        ),
        ForeignKeyConstraint(
            ["organization_id", "location_id"],
            ["locations.organization_id", "locations.id"],
            name="fk_form_templates_location",
        ),
        ForeignKeyConstraint(
            ["organization_id", "modality_id"],
            ["modalities.organization_id", "modalities.id"],
            name="fk_form_templates_modality",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    location_id: Mapped[str | None] = mapped_column(String(64), index=True)
    modality_id: Mapped[str | None] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[FormKind] = mapped_column(SAEnum(FormKind, name="form_kind"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    body: Mapped[str] = mapped_column(Text, nullable=False, default="")
    questions: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    requires_signature: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    required_before_booking: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    valid_for_days: Mapped[int | None] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class ClientFormSubmission(TenantBase):
    """Immutable client response to one version of a form template."""

    __tablename__ = "client_form_submissions"
    __table_args__ = (
        Index(
            "ix_client_form_submissions_client_submitted",
            "organization_id",
            "client_id",
            "submitted_at",
        ),
        ForeignKeyConstraint(
            ["organization_id", "client_id"],
            ["clients.organization_id", "clients.id"],
            name="fk_client_form_submissions_client",
        ),
        ForeignKeyConstraint(
            ["organization_id", "template_id"],
            ["form_templates.organization_id", "form_templates.id"],
            name="fk_client_form_submissions_template",
        ),
        ForeignKeyConstraint(
            ["organization_id", "appointment_id"],
            ["appointments.organization_id", "appointments.id"],
            name="fk_client_form_submissions_appointment",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    template_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    appointment_id: Mapped[str | None] = mapped_column(String(64), index=True)
    template_version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[FormSubmissionStatus] = mapped_column(
        SAEnum(FormSubmissionStatus, name="form_submission_status"),
        nullable=False,
        default=FormSubmissionStatus.COMPLETE,
    )
    responses: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    signed_name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    signed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    submitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    reviewed_by_user_id: Mapped[str | None] = mapped_column(String(64))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_notes: Mapped[str] = mapped_column(Text, nullable=False, default="")


class ClientSafetyFlag(TenantBase):
    """Non-clinical operational warning or booking block for a client."""

    __tablename__ = "client_safety_flags"
    __table_args__ = (
        Index(
            "ix_client_safety_flags_active",
            "organization_id",
            "client_id",
            "active",
        ),
        ForeignKeyConstraint(
            ["organization_id", "client_id"],
            ["clients.organization_id", "clients.id"],
            name="fk_client_safety_flags_client",
        ),
        ForeignKeyConstraint(
            ["organization_id", "modality_id"],
            ["modalities.organization_id", "modalities.id"],
            name="fk_client_safety_flags_modality",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    modality_id: Mapped[str | None] = mapped_column(String(64), index=True)
    severity: Mapped[SafetyFlagSeverity] = mapped_column(
        SAEnum(SafetyFlagSeverity, name="safety_flag_severity"), nullable=False
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    created_by_user_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class Appointment(TenantBase):
    """A booked recovery session. Resource time is reserved in appointment_resources."""

    __tablename__ = "appointments"
    __table_args__ = (
        CheckConstraint("ends_at > starts_at", name="ck_appointments_time_order"),
        UniqueConstraint("organization_id", "id", name="uq_appointments_organization_id"),
        UniqueConstraint(
            "organization_id",
            "booking_idempotency_key",
            name="uq_appointments_booking_idempotency",
        ),
        Index("ix_appointments_location_start", "organization_id", "location_id", "starts_at"),
        ForeignKeyConstraint(
            ["organization_id", "location_id"],
            ["locations.organization_id", "locations.id"],
            name="fk_appointments_location",
        ),
        ForeignKeyConstraint(
            ["organization_id", "client_id"],
            ["clients.organization_id", "clients.id"],
            name="fk_appointments_client",
        ),
        ForeignKeyConstraint(
            ["organization_id", "service_id"],
            ["services.organization_id", "services.id"],
            name="fk_appointments_service",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    location_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    client_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    service_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[AppointmentStatus] = mapped_column(
        SAEnum(AppointmentStatus, name="appointment_status"),
        nullable=False,
        default=AppointmentStatus.CONFIRMED,
    )
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    source: Mapped[str] = mapped_column(String(40), nullable=False, default="staff")
    booking_idempotency_key: Mapped[str | None] = mapped_column(String(120), index=True)
    created_by_user_id: Mapped[str | None] = mapped_column(String(64))
    staff_user_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("user_accounts.id"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    reservations: Mapped[list[AppointmentResource]] = relationship(
        back_populates="appointment", cascade="all, delete-orphan"
    )


class AppointmentResource(TenantBase):
    """Reserved resource window, including setup and turnaround buffers.

    ``reserved_from``/``reserved_to`` intentionally differ from the appointment's
    client-facing window so cleaning and filtration time cannot be double booked.
    """

    __tablename__ = "appointment_resources"
    __table_args__ = (
        CheckConstraint("reserved_to > reserved_from", name="ck_appointment_resources_time_order"),
        UniqueConstraint(
            "organization_id",
            "appointment_id",
            "resource_id",
            name="uq_appointment_resources_pair",
        ),
        Index(
            "ix_appointment_resources_window",
            "organization_id",
            "resource_id",
            "reserved_from",
            "reserved_to",
        ),
        ForeignKeyConstraint(
            ["organization_id", "appointment_id"],
            ["appointments.organization_id", "appointments.id"],
            name="fk_appointment_resources_appointment",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "resource_id"],
            ["resources.organization_id", "resources.id"],
            name="fk_appointment_resources_resource",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    appointment_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    resource_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    reserved_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reserved_to: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    appointment: Mapped[Appointment] = relationship(back_populates="reservations")


class ClientCommunicationPreference(TenantBase):
    """Client-level channel consent and opt-out state."""

    __tablename__ = "client_communication_preferences"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "client_id",
            name="uq_client_communication_preferences_client",
        ),
        ForeignKeyConstraint(
            ["organization_id", "client_id"],
            ["clients.organization_id", "clients.id"],
            name="fk_client_communication_preferences_client",
            ondelete="CASCADE",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    email_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    sms_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    marketing_email_opt_in: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    marketing_sms_opt_in: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    email_opted_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sms_opted_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_by_user_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("user_accounts.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class CommunicationTemplate(TenantBase):
    """Tenant-editable content used by manual and automated messages."""

    __tablename__ = "communication_templates"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "id",
            name="uq_communication_templates_organization_id",
        ),
        Index(
            "uq_communication_templates_global_key_channel",
            "organization_id",
            "key",
            "channel",
            unique=True,
            postgresql_where=text("location_id IS NULL"),
            sqlite_where=text("location_id IS NULL"),
        ),
        Index(
            "uq_communication_templates_location_key_channel",
            "organization_id",
            "location_id",
            "key",
            "channel",
            unique=True,
            postgresql_where=text("location_id IS NOT NULL"),
            sqlite_where=text("location_id IS NOT NULL"),
        ),
        ForeignKeyConstraint(
            ["organization_id", "location_id"],
            ["locations.organization_id", "locations.id"],
            name="fk_communication_templates_location",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    location_id: Mapped[str | None] = mapped_column(String(64), index=True)
    key: Mapped[str] = mapped_column(String(120), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    channel: Mapped[CommunicationChannel] = mapped_column(
        SAEnum(CommunicationChannel, name="communication_template_channel"), nullable=False
    )
    kind: Mapped[CommunicationKind] = mapped_column(
        SAEnum(CommunicationKind, name="communication_template_kind"), nullable=False
    )
    subject: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    body: Mapped[str] = mapped_column(Text, nullable=False)
    marketing: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class CommunicationThread(TenantBase):
    """One client conversation per studio location."""

    __tablename__ = "communication_threads"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "id",
            name="uq_communication_threads_organization_id",
        ),
        UniqueConstraint(
            "organization_id",
            "client_id",
            "location_id",
            name="uq_communication_threads_client_location",
        ),
        Index(
            "ix_communication_threads_queue",
            "organization_id",
            "location_id",
            "last_message_at",
        ),
        ForeignKeyConstraint(
            ["organization_id", "client_id"],
            ["clients.organization_id", "clients.id"],
            name="fk_communication_threads_client",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "location_id"],
            ["locations.organization_id", "locations.id"],
            name="fk_communication_threads_location",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    location_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    subject: Mapped[str] = mapped_column(String(200), nullable=False, default="Client conversation")
    closed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    unread_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class CommunicationMessage(TenantBase):
    """Inbound or outbound communication with delivery state and retry metadata."""

    __tablename__ = "communication_messages"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "automation_key",
            name="uq_communication_messages_automation_key",
        ),
        Index(
            "ix_communication_messages_outbox",
            "organization_id",
            "status",
            "scheduled_for",
        ),
        ForeignKeyConstraint(
            ["organization_id", "thread_id"],
            ["communication_threads.organization_id", "communication_threads.id"],
            name="fk_communication_messages_thread",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "client_id"],
            ["clients.organization_id", "clients.id"],
            name="fk_communication_messages_client",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "appointment_id"],
            ["appointments.organization_id", "appointments.id"],
            name="fk_communication_messages_appointment",
        ),
        ForeignKeyConstraint(
            ["organization_id", "template_id"],
            ["communication_templates.organization_id", "communication_templates.id"],
            name="fk_communication_messages_template",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    thread_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    client_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    appointment_id: Mapped[str | None] = mapped_column(String(64), index=True)
    template_id: Mapped[str | None] = mapped_column(String(64), index=True)
    direction: Mapped[CommunicationDirection] = mapped_column(
        SAEnum(CommunicationDirection, name="communication_direction"), nullable=False
    )
    channel: Mapped[CommunicationChannel] = mapped_column(
        SAEnum(CommunicationChannel, name="communication_message_channel"), nullable=False
    )
    kind: Mapped[CommunicationKind] = mapped_column(
        SAEnum(CommunicationKind, name="communication_message_kind"), nullable=False
    )
    status: Mapped[CommunicationStatus] = mapped_column(
        SAEnum(CommunicationStatus, name="communication_status"), nullable=False
    )
    marketing: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    subject: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    body: Mapped[str] = mapped_column(Text, nullable=False)
    recipient: Mapped[str] = mapped_column(String(320), nullable=False, default="")
    automation_key: Mapped[str | None] = mapped_column(String(240))
    scheduled_for: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider_message_id: Mapped[str | None] = mapped_column(String(240))
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_by_user_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("user_accounts.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class AuditEvent(TenantBase):
    """Append-only record of sensitive actions."""

    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_events_org_created", "organization_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    actor_user_id: Mapped[str | None] = mapped_column(String(64))
    actor_role: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    action: Mapped[str] = mapped_column(String(120), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(80), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


TENANT_TABLES: tuple[str, ...] = (
    "locations",
    "location_hours",
    "organization_memberships",
    "staff_profiles",
    "staff_invitations",
    "leads",
    "modalities",
    "services",
    "resources",
    "resource_operation_tasks",
    "service_resources",
    "clients",
    "client_accounts",
    "membership_plans",
    "client_memberships",
    "package_offers",
    "client_packages",
    "credit_ledger_entries",
    "form_templates",
    "client_form_submissions",
    "client_safety_flags",
    "appointments",
    "appointment_resources",
    "client_communication_preferences",
    "communication_templates",
    "communication_threads",
    "communication_messages",
    "audit_events",
)


class AssistantMemory(TenantBase):
    """A monthly goal (studio-wide) or a remembered preference/note (per staff user)."""

    __tablename__ = "assistant_memories"
    __table_args__ = (
        Index("ix_assistant_memories_kind", "organization_id", "kind"),
        UniqueConstraint(
            "organization_id", "kind", "metric", "period", name="uq_assistant_memories_goal"
        ),
    )

    id: Mapped[str] = mapped_column(
        String(64), primary_key=True, default=lambda: generate_id("mem")
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    user_id: Mapped[str | None] = mapped_column(String(64))
    metric: Mapped[str | None] = mapped_column(String(40))
    period: Mapped[str | None] = mapped_column(String(7))
    target: Mapped[float | None] = mapped_column(Float)
    text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class ClientDocument(TenantBase):
    """A file kept on a client's profile, such as a paper waiver or a signed agreement."""

    __tablename__ = "client_documents"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "client_id"],
            ["clients.organization_id", "clients.id"],
            ondelete="RESTRICT",
            name="fk_client_documents_client",
        ),
        CheckConstraint("size_bytes > 0", name="ck_client_documents_size_positive"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(40), nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[bytes] = deferred(mapped_column(LargeBinary, nullable=False))
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    uploaded_by_user_id: Mapped[str | None] = mapped_column(String(64))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class QuickBooksConnection(TenantBase):
    """The studio's link to one QuickBooks Online company. Tokens are encrypted at rest."""

    __tablename__ = "quickbooks_connections"
    __table_args__ = (UniqueConstraint("organization_id", name="uq_quickbooks_connections_org"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    realm_id: Mapped[str] = mapped_column(String(64), nullable=False)
    company_name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    access_token_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    refresh_token_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    access_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    refresh_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    sync_from: Mapped[date] = mapped_column(Date, nullable=False)
    connected_by_user_id: Mapped[str | None] = mapped_column(String(64))
    connected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str] = mapped_column(Text, nullable=False, default="")


class QuickBooksSyncRecord(TenantBase):
    """Which CRM record became which QuickBooks record, so nothing is sent twice."""

    __tablename__ = "quickbooks_sync_records"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "realm_id",
            "entity_type",
            "local_id",
            name="uq_quickbooks_sync_records_local",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    realm_id: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    local_id: Mapped[str] = mapped_column(String(64), nullable=False)
    quickbooks_id: Mapped[str] = mapped_column(String(64), nullable=False)
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
