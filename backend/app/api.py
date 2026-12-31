"""Authenticated Wellness CRM API."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from . import database as database_context
from . import staff_pay
from .audit import record_audit_event
from .authorization import Permission, role_has_permission
from .availability import list_availability
from .billing import (
    BillingError,
    create_invoice,
    create_payment,
    create_refund,
    create_sale,
    get_invoice_response,
    mark_payment_canceled,
    mark_payment_failed,
    mark_payment_succeeded,
    mark_refund_failed,
    mark_refund_succeeded,
    queue_receipt,
    sync_stripe_payment,
    validate_demo_card,
)
from .booking import create_appointment, validate_staff
from .communications import queue_appointment_notifications, queue_client_account_alert
from .database import TenantSession, bind_session_to_organization
from .dependencies import Principal, get_db, require_location_access, require_permission
from .eligibility import evaluate_client_eligibility
from .models import (
    TERMINAL_APPOINTMENT_STATUSES,
    Appointment,
    AppointmentResource,
    AppointmentStatus,
    Client,
    ClientFormSubmission,
    ClientMembership,
    ClientMembershipStatus,
    ClientPackage,
    ClientSafetyFlag,
    ClientStatus,
    CommunicationKind,
    CreditEntryType,
    CreditLedgerEntry,
    FinancialEvent,
    FormKind,
    FormSubmissionStatus,
    FormTemplate,
    Invoice,
    Location,
    MembershipPlan,
    Modality,
    Organization,
    PackageOffer,
    Payment,
    ProductOffer,
    Refund,
    Resource,
    ResourceOperationTask,
    ResourceStatus,
    ResourceTaskStatus,
    ResourceTaskType,
    Service,
    ServiceResource,
    generate_id,
)
from .payments import (
    PaymentConfigurationError,
    PaymentProviderError,
    StripePaymentIntentObject,
    StripeRefundObject,
    get_stripe_gateway,
)
from .resource_operations import (
    active_blocking_task_exists,
    create_resource_task,
    create_turnaround_tasks,
    require_turnaround_complete,
    update_resource_task,
)
from .schemas import (
    AppointmentCreate,
    AppointmentResponse,
    AppointmentStaffUpdate,
    AppointmentStatusUpdate,
    AvailabilityResponse,
    ClientCommerceResponse,
    ClientCreate,
    ClientMembershipCreate,
    ClientMembershipResponse,
    ClientMembershipUpdate,
    ClientPackageCreate,
    ClientPackageResponse,
    ClientResponse,
    ClientSafetyResponse,
    ClientUpdate,
    CommerceCatalogResponse,
    CreditAdjustmentCreate,
    CreditBalance,
    CreditLedgerEntryResponse,
    DashboardMetric,
    DashboardResponse,
    DemoCardDetails,
    EligibilityResponse,
    FormQuestion,
    FormResponseValue,
    FormSubmissionCreate,
    FormSubmissionResponse,
    FormSubmissionReview,
    FormTemplateCreate,
    FormTemplateResponse,
    FormTemplateUpdate,
    InvoiceCreate,
    InvoiceResponse,
    LocationResponse,
    LocationSalesTaxUpdate,
    MembershipPlanCreate,
    MembershipPlanResponse,
    MembershipPlanUpdate,
    ModalityResponse,
    PackageOfferCreate,
    PackageOfferResponse,
    PackageOfferUpdate,
    PaymentCreate,
    ProductOfferCreate,
    ProductOfferResponse,
    ProductOfferUpdate,
    ReceiptResponse,
    RefundCreate,
    ResourceCreate,
    ResourceResponse,
    ResourceTaskCreate,
    ResourceTaskResponse,
    ResourceTaskUpdate,
    ResourceUpdate,
    SafetyFlagCreate,
    SafetyFlagResponse,
    SafetyFlagUpdate,
    SaleCreate,
    ServiceCreate,
    ServiceResponse,
    ServiceUpdate,
    SessionResponse,
    StripeWebhookResponse,
)

router = APIRouter(prefix="/api/v1")

QUESTION_ADAPTER = TypeAdapter(list[FormQuestion])
RESPONSE_ADAPTER = TypeAdapter(dict[str, FormResponseValue])

APPOINTMENT_TRANSITIONS: dict[AppointmentStatus, frozenset[AppointmentStatus]] = {
    AppointmentStatus.DRAFT: frozenset(
        {AppointmentStatus.HELD, AppointmentStatus.CONFIRMED, AppointmentStatus.CANCELED}
    ),
    AppointmentStatus.HELD: frozenset({AppointmentStatus.CONFIRMED, AppointmentStatus.CANCELED}),
    AppointmentStatus.CONFIRMED: frozenset(
        {
            AppointmentStatus.CHECKED_IN,
            AppointmentStatus.CANCELED,
            AppointmentStatus.LATE_CANCELED,
            AppointmentStatus.NO_SHOW,
        }
    ),
    AppointmentStatus.CHECKED_IN: frozenset(
        {AppointmentStatus.READY, AppointmentStatus.CANCELED, AppointmentStatus.NO_SHOW}
    ),
    AppointmentStatus.READY: frozenset({AppointmentStatus.IN_SERVICE, AppointmentStatus.CANCELED}),
    AppointmentStatus.IN_SERVICE: frozenset(
        {AppointmentStatus.TURNAROUND_REQUIRED, AppointmentStatus.COMPLETED}
    ),
    AppointmentStatus.TURNAROUND_REQUIRED: frozenset({AppointmentStatus.COMPLETED}),
}
SERVICE_WORKFLOW_STATUSES = frozenset(
    {
        AppointmentStatus.READY,
        AppointmentStatus.IN_SERVICE,
        AppointmentStatus.TURNAROUND_REQUIRED,
        AppointmentStatus.COMPLETED,
    }
)
RELEASE_RESERVATION_STATUSES = frozenset(
    {
        AppointmentStatus.CANCELED,
        AppointmentStatus.LATE_CANCELED,
        AppointmentStatus.NO_SHOW,
    }
)
MEMBERSHIP_TRANSITIONS: dict[ClientMembershipStatus, frozenset[ClientMembershipStatus]] = {
    ClientMembershipStatus.PENDING: frozenset(
        {ClientMembershipStatus.ACTIVE, ClientMembershipStatus.CANCELED}
    ),
    ClientMembershipStatus.ACTIVE: frozenset(
        {
            ClientMembershipStatus.PAUSED,
            ClientMembershipStatus.PAST_DUE,
            ClientMembershipStatus.CANCELED,
            ClientMembershipStatus.EXPIRED,
        }
    ),
    ClientMembershipStatus.PAUSED: frozenset(
        {
            ClientMembershipStatus.ACTIVE,
            ClientMembershipStatus.CANCELED,
            ClientMembershipStatus.EXPIRED,
        }
    ),
    ClientMembershipStatus.PAST_DUE: frozenset(
        {
            ClientMembershipStatus.ACTIVE,
            ClientMembershipStatus.PAUSED,
            ClientMembershipStatus.CANCELED,
            ClientMembershipStatus.EXPIRED,
        }
    ),
}

AGREEMENT_QUESTIONS = "Purchase agreements are signed by name; put the terms in the agreement text"


def _require_location(database: TenantSession, principal: Principal, location_id: str) -> Location:
    require_location_access(principal, location_id)
    location = database.get(Location, location_id)
    if location is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Location not found")
    return location


def _require_modality(database: TenantSession, modality_id: str) -> Modality:
    modality = database.get(Modality, modality_id)
    if modality is None or not modality.active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Modality not found")
    return modality


def _flush_or_conflict(database: TenantSession, detail: str) -> None:
    try:
        database.flush()
    except IntegrityError as error:
        database.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail) from error


def _normalized_email(value: str) -> str:
    return value.strip().lower()


def _require_client(database: TenantSession, client_id: str) -> Client:
    client = database.get(Client, client_id)
    if client is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client not found")
    return client


def _communication_location_id(database: TenantSession, client: Client) -> str | None:
    if client.home_location_id is not None:
        return client.home_location_id
    return database.execute(
        select(Location.id).where(Location.active.is_(True)).order_by(Location.name).limit(1)
    ).scalar_one_or_none()


def _form_template_response(template: FormTemplate) -> FormTemplateResponse:
    return FormTemplateResponse(
        id=template.id,
        location_id=template.location_id,
        modality_id=template.modality_id,
        name=template.name,
        kind=template.kind,
        version=template.version,
        body=template.body,
        questions=QUESTION_ADAPTER.validate_json(template.questions),
        requires_signature=template.requires_signature,
        required_before_booking=template.required_before_booking,
        valid_for_days=template.valid_for_days,
        active=template.active,
        created_at=template.created_at,
    )


def _form_submission_response(
    submission: ClientFormSubmission,
) -> FormSubmissionResponse:
    return FormSubmissionResponse(
        id=submission.id,
        client_id=submission.client_id,
        template_id=submission.template_id,
        appointment_id=submission.appointment_id,
        template_version=submission.template_version,
        status=submission.status,
        responses=RESPONSE_ADAPTER.validate_json(submission.responses),
        signed_name=submission.signed_name,
        signed_at=submission.signed_at,
        expires_at=submission.expires_at,
        submitted_at=submission.submitted_at,
        reviewed_by_user_id=submission.reviewed_by_user_id,
        reviewed_at=submission.reviewed_at,
        review_notes=submission.review_notes,
    )


@router.get("/session", response_model=SessionResponse)
def session_details(
    principal: Annotated[Principal, Depends(require_permission(Permission.ORGANIZATION_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> SessionResponse:
    organization = database.get(Organization, principal.organization_id)
    assert organization is not None
    return SessionResponse(
        organization_id=organization.id,
        organization_name=organization.name,
        organization_slug=organization.slug,
        timezone=organization.timezone,
        role=principal.role,
        location_ids=list(principal.location_ids),
        all_locations=principal.all_locations,
        demo_available=principal.demo_available,
    )


@router.get("/locations", response_model=list[LocationResponse])
def list_locations(
    principal: Annotated[Principal, Depends(require_permission(Permission.LOCATION_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> list[Location]:
    statement = select(Location).where(Location.active.is_(True)).order_by(Location.name)
    if not principal.all_locations:
        statement = statement.where(Location.id.in_(principal.location_ids))
    return list(database.execute(statement).scalars().all())


@router.get("/modalities", response_model=list[ModalityResponse])
def list_modalities(
    _principal: Annotated[Principal, Depends(require_permission(Permission.CATALOG_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> list[Modality]:
    return list(
        database.execute(
            select(Modality).where(Modality.active.is_(True)).order_by(Modality.name)
        ).scalars()
    )


@router.get("/services", response_model=list[ServiceResponse])
def list_services(
    principal: Annotated[Principal, Depends(require_permission(Permission.CATALOG_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
    location_id: Annotated[str | None, Query()] = None,
) -> list[Service]:
    statement = select(Service).where(Service.active.is_(True)).order_by(Service.name)
    if location_id is not None:
        require_location_access(principal, location_id)
        statement = statement.where(Service.location_id == location_id)
    elif not principal.all_locations:
        statement = statement.where(Service.location_id.in_(principal.location_ids))
    return list(database.execute(statement).scalars().all())


@router.post("/services", response_model=ServiceResponse, status_code=201)
def create_service(
    request: ServiceCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.CATALOG_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> Service:
    _require_location(database, principal, request.location_id)
    _require_modality(database, request.modality_id)
    resource_ids = set(request.resource_ids)
    resources = list(
        database.execute(select(Resource).where(Resource.id.in_(resource_ids))).scalars()
    )
    if len(resources) != len(resource_ids) or any(
        resource.location_id != request.location_id or resource.modality_id != request.modality_id
        for resource in resources
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Compatible resources must belong to the selected location and modality",
        )

    service = Service(
        id=generate_id("service"),
        organization_id=principal.organization_id,
        location_id=request.location_id,
        modality_id=request.modality_id,
        name=request.name.strip(),
        description=request.description.strip(),
        duration_minutes=request.duration_minutes,
        setup_buffer_minutes=request.setup_buffer_minutes,
        turnaround_buffer_minutes=request.turnaround_buffer_minutes,
        price_cents=request.price_cents,
        requires_staff=request.requires_staff,
    )
    database.add(service)
    for resource in resources:
        database.add(
            ServiceResource(
                id=generate_id("service_resource"),
                organization_id=principal.organization_id,
                service_id=service.id,
                resource_id=resource.id,
            )
        )
    record_audit_event(
        database,
        principal,
        action="service.create",
        entity_type="service",
        entity_id=service.id,
        detail={"location_id": service.location_id, "resource_ids": sorted(resource_ids)},
    )
    _flush_or_conflict(database, "A service with this name already exists at the location")
    return service


@router.patch("/services/{service_id}", response_model=ServiceResponse)
def update_service(
    service_id: str,
    request: ServiceUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.CATALOG_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> Service:
    service = database.get(Service, service_id)
    if service is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Service not found")
    _require_location(database, principal, service.location_id)
    fields = request.model_fields_set
    if "name" in fields and request.name is not None:
        service.name = request.name.strip()
    if "description" in fields and request.description is not None:
        service.description = request.description.strip()
    if "duration_minutes" in fields and request.duration_minutes is not None:
        service.duration_minutes = request.duration_minutes
    if "setup_buffer_minutes" in fields and request.setup_buffer_minutes is not None:
        service.setup_buffer_minutes = request.setup_buffer_minutes
    if "turnaround_buffer_minutes" in fields and request.turnaround_buffer_minutes is not None:
        service.turnaround_buffer_minutes = request.turnaround_buffer_minutes
    if "price_cents" in fields and request.price_cents is not None:
        service.price_cents = request.price_cents
    if "requires_staff" in fields and request.requires_staff is not None:
        service.requires_staff = request.requires_staff
    if "active" in fields and request.active is not None:
        service.active = request.active
    if "resource_ids" in fields and request.resource_ids is not None:
        resource_ids = set(request.resource_ids)
        resources = list(
            database.execute(select(Resource).where(Resource.id.in_(resource_ids))).scalars()
        )
        if len(resources) != len(resource_ids) or any(
            resource.location_id != service.location_id
            or resource.modality_id != service.modality_id
            for resource in resources
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Compatible resources must belong to the service location and modality",
            )
        capabilities = list(
            database.execute(
                select(ServiceResource).where(ServiceResource.service_id == service.id)
            ).scalars()
        )
        existing_resource_ids = {capability.resource_id for capability in capabilities}
        for capability in capabilities:
            if capability.resource_id not in resource_ids:
                database.delete(capability)
        for resource in resources:
            if resource.id not in existing_resource_ids:
                database.add(
                    ServiceResource(
                        id=generate_id("service_resource"),
                        organization_id=principal.organization_id,
                        service_id=service.id,
                        resource_id=resource.id,
                    )
                )
    record_audit_event(
        database,
        principal,
        action="service.update",
        entity_type="service",
        entity_id=service.id,
        detail={"fields": sorted(fields)},
    )
    _flush_or_conflict(database, "A service with this name already exists at the location")
    return service


@router.get("/resources", response_model=list[ResourceResponse])
def list_resources(
    principal: Annotated[Principal, Depends(require_permission(Permission.RESOURCE_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
    location_id: Annotated[str | None, Query()] = None,
) -> list[Resource]:
    statement = select(Resource).order_by(Resource.name)
    if location_id is not None:
        require_location_access(principal, location_id)
        statement = statement.where(Resource.location_id == location_id)
    elif not principal.all_locations:
        statement = statement.where(Resource.location_id.in_(principal.location_ids))
    return list(database.execute(statement).scalars().all())


@router.post("/resources", response_model=ResourceResponse, status_code=201)
def create_resource(
    request: ResourceCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.RESOURCE_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> Resource:
    _require_location(database, principal, request.location_id)
    _require_modality(database, request.modality_id)
    resource = Resource(
        id=generate_id("resource"),
        organization_id=principal.organization_id,
        location_id=request.location_id,
        modality_id=request.modality_id,
        name=request.name.strip(),
        kind=request.kind,
        status=request.status,
        capacity=request.capacity,
        notes=request.notes.strip(),
    )
    database.add(resource)
    record_audit_event(
        database,
        principal,
        action="resource.create",
        entity_type="resource",
        entity_id=resource.id,
        detail={"location_id": resource.location_id, "status": resource.status.value},
    )
    _flush_or_conflict(database, "A resource with this name already exists at the location")
    return resource


@router.patch("/resources/{resource_id}", response_model=ResourceResponse)
def update_resource(
    resource_id: str,
    request: ResourceUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.RESOURCE_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> Resource:
    resource = database.get(Resource, resource_id)
    if resource is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found")
    _require_location(database, principal, resource.location_id)
    fields = request.model_fields_set
    if "name" in fields and request.name is not None:
        resource.name = request.name.strip()
    if "kind" in fields and request.kind is not None:
        resource.kind = request.kind
    if "status" in fields and request.status is not None:
        if request.status == ResourceStatus.AVAILABLE and active_blocking_task_exists(
            database, resource.id
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Complete or cancel booking-blocking tasks before reopening the resource",
            )
        resource.status = request.status
    if "capacity" in fields and request.capacity is not None:
        resource.capacity = request.capacity
    if "notes" in fields and request.notes is not None:
        resource.notes = request.notes.strip()
    record_audit_event(
        database,
        principal,
        action="resource.update",
        entity_type="resource",
        entity_id=resource.id,
        detail={"fields": sorted(fields), "status": resource.status.value},
    )
    _flush_or_conflict(database, "A resource with this name already exists at the location")
    return resource


@router.get("/resource-tasks", response_model=list[ResourceTaskResponse])
def list_resource_tasks(
    principal: Annotated[Principal, Depends(require_permission(Permission.RESOURCE_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
    location_id: Annotated[str | None, Query()] = None,
    resource_id: Annotated[str | None, Query()] = None,
    task_status: Annotated[ResourceTaskStatus | None, Query(alias="status")] = None,
    task_type: Annotated[ResourceTaskType | None, Query()] = None,
) -> list[ResourceOperationTask]:
    statement = select(ResourceOperationTask).order_by(
        ResourceOperationTask.status,
        ResourceOperationTask.due_at,
        ResourceOperationTask.created_at.desc(),
    )
    if location_id is not None:
        require_location_access(principal, location_id)
        statement = statement.where(ResourceOperationTask.location_id == location_id)
    elif not principal.all_locations:
        statement = statement.where(ResourceOperationTask.location_id.in_(principal.location_ids))
    if resource_id is not None:
        statement = statement.where(ResourceOperationTask.resource_id == resource_id)
    if task_status is not None:
        statement = statement.where(ResourceOperationTask.status == task_status)
    if task_type is not None:
        statement = statement.where(ResourceOperationTask.task_type == task_type)
    return list(database.execute(statement).scalars())


@router.post("/resource-tasks", response_model=ResourceTaskResponse, status_code=201)
def create_resource_operation_task(
    request: ResourceTaskCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.RESOURCE_OPERATE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> ResourceOperationTask:
    try:
        return create_resource_task(database, principal, request)
    except IntegrityError as error:
        database.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This appointment already has the requested resource task",
        ) from error


@router.patch("/resource-tasks/{task_id}", response_model=ResourceTaskResponse)
def update_resource_operation_task(
    task_id: str,
    request: ResourceTaskUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.RESOURCE_OPERATE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> ResourceOperationTask:
    task = database.get(ResourceOperationTask, task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource task not found")
    return update_resource_task(database, principal, task, request)


@router.get("/clients", response_model=list[ClientResponse])
def list_clients(
    _principal: Annotated[Principal, Depends(require_permission(Permission.CLIENT_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
    query: Annotated[str | None, Query(max_length=200)] = None,
    client_status: Annotated[ClientStatus | None, Query(alias="status")] = None,
) -> list[Client]:
    statement = select(Client).order_by(Client.last_name, Client.first_name)
    for term in (query or "").split():
        pattern = f"%{term}%"
        statement = statement.where(
            or_(
                Client.first_name.ilike(pattern),
                Client.last_name.ilike(pattern),
                Client.email.ilike(pattern),
                Client.phone.ilike(pattern),
            )
        )
    if client_status is not None:
        statement = statement.where(Client.status == client_status)
    return list(database.execute(statement).scalars())


@router.post("/clients", response_model=ClientResponse, status_code=201)
def create_client(
    request: ClientCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.CLIENT_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> Client:
    if request.home_location_id is not None:
        _require_location(database, principal, request.home_location_id)
    client = Client(
        id=generate_id("client"),
        organization_id=principal.organization_id,
        first_name=request.first_name.strip(),
        last_name=request.last_name.strip(),
        email=_normalized_email(request.email),
        phone=request.phone.strip(),
        postal_code=request.postal_code.strip(),
        city=request.city.strip(),
        date_of_birth=request.date_of_birth,
        home_location_id=request.home_location_id,
        notes=request.notes.strip(),
    )
    database.add(client)
    record_audit_event(
        database,
        principal,
        action="client.create",
        entity_type="client",
        entity_id=client.id,
        detail={"home_location_id": client.home_location_id},
    )
    _flush_or_conflict(database, "A client with this email already exists")
    return client


@router.patch("/clients/{client_id}", response_model=ClientResponse)
def update_client(
    client_id: str,
    request: ClientUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.CLIENT_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> Client:
    client = database.get(Client, client_id)
    if client is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client not found")
    fields = request.model_fields_set
    if "first_name" in fields and request.first_name is not None:
        client.first_name = request.first_name.strip()
    if "last_name" in fields and request.last_name is not None:
        client.last_name = request.last_name.strip()
    if "email" in fields and request.email is not None:
        client.email = _normalized_email(request.email)
    if "phone" in fields and request.phone is not None:
        client.phone = request.phone.strip()
    if "postal_code" in fields and request.postal_code is not None:
        client.postal_code = request.postal_code.strip()
    if "city" in fields and request.city is not None:
        client.city = request.city.strip()
    if "date_of_birth" in fields:
        client.date_of_birth = request.date_of_birth
    if "status" in fields and request.status is not None:
        client.status = request.status
    if "home_location_id" in fields:
        if request.home_location_id is not None:
            _require_location(database, principal, request.home_location_id)
        client.home_location_id = request.home_location_id
    if "notes" in fields and request.notes is not None:
        client.notes = request.notes.strip()
    record_audit_event(
        database,
        principal,
        action="client.update",
        entity_type="client",
        entity_id=client.id,
        detail={"fields": sorted(fields)},
    )
    _flush_or_conflict(database, "A client with this email already exists")
    return client


def _client_commerce_response(database: TenantSession, client_id: str) -> ClientCommerceResponse:
    memberships = list(
        database.execute(
            select(ClientMembership)
            .where(ClientMembership.client_id == client_id)
            .order_by(ClientMembership.created_at.desc())
        ).scalars()
    )
    packages = list(
        database.execute(
            select(ClientPackage)
            .where(ClientPackage.client_id == client_id)
            .order_by(ClientPackage.issued_at.desc())
        ).scalars()
    )
    entries = list(
        database.execute(
            select(CreditLedgerEntry)
            .where(CreditLedgerEntry.client_id == client_id)
            .order_by(CreditLedgerEntry.created_at.desc())
        ).scalars()
    )
    balances_by_modality: dict[str | None, int] = {}
    for entry in entries:
        balances_by_modality[entry.modality_id] = (
            balances_by_modality.get(entry.modality_id, 0) + entry.amount
        )
    balances = [
        CreditBalance(modality_id=modality_id, balance=balance)
        for modality_id, balance in sorted(
            balances_by_modality.items(), key=lambda item: (item[0] is not None, item[0] or "")
        )
    ]
    return ClientCommerceResponse(
        memberships=[ClientMembershipResponse.model_validate(item) for item in memberships],
        packages=[ClientPackageResponse.model_validate(item) for item in packages],
        credit_entries=[CreditLedgerEntryResponse.model_validate(item) for item in entries],
        balances=balances,
    )


@router.get("/commerce/catalog", response_model=CommerceCatalogResponse)
def get_commerce_catalog(
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMERCE_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
    include_inactive: Annotated[bool, Query()] = False,
) -> CommerceCatalogResponse:
    if include_inactive and not role_has_permission(principal.role, Permission.COMMERCE_MANAGE):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Inactive commerce offers require management permission",
        )
    plan_statement = select(MembershipPlan).order_by(MembershipPlan.name)
    package_statement = select(PackageOffer).order_by(PackageOffer.name)
    product_statement = select(ProductOffer).order_by(ProductOffer.category, ProductOffer.name)
    if not include_inactive:
        plan_statement = plan_statement.where(MembershipPlan.active.is_(True))
        package_statement = package_statement.where(PackageOffer.active.is_(True))
        product_statement = product_statement.where(ProductOffer.active.is_(True))
    return CommerceCatalogResponse(
        membership_plans=[
            MembershipPlanResponse.model_validate(item)
            for item in database.execute(plan_statement).scalars()
        ],
        package_offers=[
            PackageOfferResponse.model_validate(item)
            for item in database.execute(package_statement).scalars()
        ],
        product_offers=[
            ProductOfferResponse.model_validate(item)
            for item in database.execute(product_statement).scalars()
        ],
    )


@router.post("/membership-plans", response_model=MembershipPlanResponse, status_code=201)
def create_membership_plan(
    request: MembershipPlanCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMERCE_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> MembershipPlan:
    if request.modality_id is not None:
        _require_modality(database, request.modality_id)
    plan = MembershipPlan(
        id=generate_id("membership_plan"),
        organization_id=principal.organization_id,
        modality_id=request.modality_id,
        name=request.name.strip(),
        description=request.description.strip(),
        price_cents=request.price_cents,
        billing_interval=request.billing_interval,
        included_credits=request.included_credits,
    )
    database.add(plan)
    record_audit_event(
        database,
        principal,
        action="membership_plan.create",
        entity_type="membership_plan",
        entity_id=plan.id,
        detail={"included_credits": plan.included_credits, "price_cents": plan.price_cents},
    )
    _flush_or_conflict(database, "A membership plan with this name already exists")
    return plan


@router.patch("/membership-plans/{plan_id}", response_model=MembershipPlanResponse)
def update_membership_plan(
    plan_id: str,
    request: MembershipPlanUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMERCE_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> MembershipPlan:
    plan = database.get(MembershipPlan, plan_id)
    if plan is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Membership plan not found"
        )
    plan.active = request.active
    record_audit_event(
        database,
        principal,
        action="membership_plan.update",
        entity_type="membership_plan",
        entity_id=plan.id,
        detail={"active": plan.active},
    )
    database.flush()
    return plan


@router.post("/package-offers", response_model=PackageOfferResponse, status_code=201)
def create_package_offer(
    request: PackageOfferCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMERCE_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> PackageOffer:
    if request.modality_id is not None:
        _require_modality(database, request.modality_id)
    offer = PackageOffer(
        id=generate_id("package_offer"),
        organization_id=principal.organization_id,
        modality_id=request.modality_id,
        name=request.name.strip(),
        description=request.description.strip(),
        price_cents=request.price_cents,
        included_credits=request.included_credits,
        valid_for_days=request.valid_for_days,
    )
    database.add(offer)
    record_audit_event(
        database,
        principal,
        action="package_offer.create",
        entity_type="package_offer",
        entity_id=offer.id,
        detail={"included_credits": offer.included_credits, "price_cents": offer.price_cents},
    )
    _flush_or_conflict(database, "A package offer with this name already exists")
    return offer


@router.patch("/package-offers/{offer_id}", response_model=PackageOfferResponse)
def update_package_offer(
    offer_id: str,
    request: PackageOfferUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMERCE_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> PackageOffer:
    offer = database.get(PackageOffer, offer_id)
    if offer is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Package offer not found")
    offer.active = request.active
    record_audit_event(
        database,
        principal,
        action="package_offer.update",
        entity_type="package_offer",
        entity_id=offer.id,
        detail={"active": offer.active},
    )
    database.flush()
    return offer


@router.post("/product-offers", response_model=ProductOfferResponse, status_code=201)
def create_product_offer(
    request: ProductOfferCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMERCE_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> ProductOffer:
    product = ProductOffer(
        id=generate_id("product"),
        organization_id=principal.organization_id,
        name=request.name.strip(),
        description=request.description.strip(),
        category=request.category,
        price_cents=request.price_cents,
        taxable=request.taxable,
    )
    database.add(product)
    record_audit_event(
        database,
        principal,
        action="product_offer.create",
        entity_type="product_offer",
        entity_id=product.id,
        detail={"category": product.category.value, "price_cents": product.price_cents},
    )
    _flush_or_conflict(database, "A product with this name already exists")
    return product


@router.patch("/product-offers/{product_id}", response_model=ProductOfferResponse)
def update_product_offer(
    product_id: str,
    request: ProductOfferUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMERCE_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> ProductOffer:
    product = database.get(ProductOffer, product_id)
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    changes = request.model_dump(exclude_none=True)
    for field, value in changes.items():
        setattr(product, field, value)
    record_audit_event(
        database,
        principal,
        action="product_offer.update",
        entity_type="product_offer",
        entity_id=product.id,
        detail=changes,
    )
    database.flush()
    return product


@router.patch("/locations/{location_id}/sales-tax", response_model=LocationResponse)
def update_location_sales_tax(
    location_id: str,
    request: LocationSalesTaxUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMERCE_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> Location:
    require_location_access(principal, location_id)
    location = database.get(Location, location_id)
    if location is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Location not found")
    location.sales_tax_rate_bps = request.sales_tax_rate_bps
    record_audit_event(
        database,
        principal,
        action="location.sales_tax",
        entity_type="location",
        entity_id=location.id,
        detail={"sales_tax_rate_bps": request.sales_tax_rate_bps},
    )
    database.flush()
    return location


@router.get("/clients/{client_id}/commerce", response_model=ClientCommerceResponse)
def get_client_commerce(
    client_id: str,
    _principal: Annotated[Principal, Depends(require_permission(Permission.COMMERCE_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> ClientCommerceResponse:
    _require_client(database, client_id)
    return _client_commerce_response(database, client_id)


@router.post(
    "/clients/{client_id}/memberships",
    response_model=ClientCommerceResponse,
    status_code=201,
)
def create_client_membership(
    client_id: str,
    request: ClientMembershipCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMERCE_SELL))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> ClientCommerceResponse:
    client = _require_client(database, client_id)
    plan = database.get(MembershipPlan, request.plan_id)
    if plan is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Membership plan not found"
        )
    if not plan.active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Membership plan is inactive"
        )
    existing = database.execute(
        select(ClientMembership.id).where(
            ClientMembership.client_id == client_id,
            ClientMembership.plan_id == plan.id,
            ClientMembership.status.in_(
                {
                    ClientMembershipStatus.PENDING,
                    ClientMembershipStatus.ACTIVE,
                    ClientMembershipStatus.PAUSED,
                    ClientMembershipStatus.PAST_DUE,
                }
            ),
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Client already has a current enrollment in this plan",
        )
    membership = ClientMembership(
        id=generate_id("membership"),
        organization_id=principal.organization_id,
        client_id=client_id,
        plan_id=plan.id,
        status=ClientMembershipStatus.ACTIVE,
        starts_on=request.starts_on,
        renews_on=request.renews_on,
        status_reason="Initial enrollment",
    )
    database.add(membership)
    database.flush()
    if plan.included_credits > 0:
        database.add(
            CreditLedgerEntry(
                id=generate_id("credit"),
                organization_id=principal.organization_id,
                client_id=client_id,
                modality_id=plan.modality_id,
                membership_id=membership.id,
                entry_type=CreditEntryType.MEMBERSHIP_GRANT,
                amount=plan.included_credits,
                reason=f"Initial {plan.name} credit grant",
                reference_key=f"membership:{membership.id}:initial",
                actor_user_id=principal.user_id,
            )
        )
    record_audit_event(
        database,
        principal,
        action="client_membership.create",
        entity_type="client_membership",
        entity_id=membership.id,
        detail={"client_id": client_id, "plan_id": plan.id},
    )
    _flush_or_conflict(database, "Membership enrollment could not be created")
    notification_location_id = _communication_location_id(database, client)
    if notification_location_id is not None:
        queue_client_account_alert(
            database,
            client=client,
            location_id=notification_location_id,
            automation_key=f"membership:{membership.id}:created",
            account_update=(
                f"Your {plan.name} membership is active with {plan.included_credits} visit credits."
            ),
            actor=principal.role.value,
        )
    return _client_commerce_response(database, client_id)


@router.patch("/client-memberships/{membership_id}", response_model=ClientCommerceResponse)
def update_client_membership(
    membership_id: str,
    request: ClientMembershipUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMERCE_SELL))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> ClientCommerceResponse:
    membership = database.get(ClientMembership, membership_id)
    if membership is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Membership not found")
    if request.status not in MEMBERSHIP_TRANSITIONS.get(membership.status, frozenset()):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Cannot move membership from {membership.status.value} to {request.status.value}"
            ),
        )
    previous_status = membership.status
    membership.status = request.status
    membership.status_reason = request.reason.strip()
    membership.ends_on = request.ends_on
    record_audit_event(
        database,
        principal,
        action="client_membership.status_update",
        entity_type="client_membership",
        entity_id=membership.id,
        detail={
            "from": previous_status.value,
            "to": membership.status.value,
            "reason": membership.status_reason,
        },
    )
    database.flush()
    return _client_commerce_response(database, membership.client_id)


@router.post(
    "/clients/{client_id}/packages",
    response_model=ClientCommerceResponse,
    status_code=201,
)
def create_client_package(
    client_id: str,
    request: ClientPackageCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMERCE_SELL))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> ClientCommerceResponse:
    client = _require_client(database, client_id)
    offer = database.get(PackageOffer, request.package_offer_id)
    if offer is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Package offer not found")
    if not offer.active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Package offer is inactive"
        )
    issued_at = datetime.now(timezone.utc)
    package = ClientPackage(
        id=generate_id("client_package"),
        organization_id=principal.organization_id,
        client_id=client_id,
        package_offer_id=offer.id,
        credits_granted=offer.included_credits,
        issued_at=issued_at,
        expires_at=issued_at + timedelta(days=offer.valid_for_days),
        note=request.note.strip(),
    )
    database.add(package)
    database.flush()
    database.add(
        CreditLedgerEntry(
            id=generate_id("credit"),
            organization_id=principal.organization_id,
            client_id=client_id,
            modality_id=offer.modality_id,
            client_package_id=package.id,
            entry_type=CreditEntryType.PACKAGE_GRANT,
            amount=offer.included_credits,
            reason=f"{offer.name} package issued: {package.note}",
            reference_key=f"package:{request.reference_key.strip()}:grant",
            actor_user_id=principal.user_id,
        )
    )
    record_audit_event(
        database,
        principal,
        action="client_package.create",
        entity_type="client_package",
        entity_id=package.id,
        detail={"client_id": client_id, "package_offer_id": offer.id},
    )
    _flush_or_conflict(database, "Package could not be issued")
    notification_location_id = _communication_location_id(database, client)
    if notification_location_id is not None:
        queue_client_account_alert(
            database,
            client=client,
            location_id=notification_location_id,
            automation_key=f"package:{package.id}:created",
            account_update=(
                f"Your {offer.name} package added {offer.included_credits} visit credits."
            ),
            actor=principal.role.value,
        )
    return _client_commerce_response(database, client_id)


@router.post(
    "/clients/{client_id}/credit-adjustments",
    response_model=ClientCommerceResponse,
    status_code=201,
)
def create_credit_adjustment(
    client_id: str,
    request: CreditAdjustmentCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.CREDIT_ADJUST))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> ClientCommerceResponse:
    client = _require_client(database, client_id)
    database.execute(select(Client.id).where(Client.id == client_id).with_for_update())
    if request.amount == 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Credit adjustment amount cannot be zero",
        )
    if request.modality_id is not None:
        _require_modality(database, request.modality_id)
    balance_statement = select(func.coalesce(func.sum(CreditLedgerEntry.amount), 0)).where(
        CreditLedgerEntry.client_id == client_id
    )
    if request.modality_id is None:
        balance_statement = balance_statement.where(CreditLedgerEntry.modality_id.is_(None))
    else:
        balance_statement = balance_statement.where(
            CreditLedgerEntry.modality_id == request.modality_id
        )
    current_balance = int(database.execute(balance_statement).scalar_one())
    if current_balance + request.amount < 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Credit adjustment would create a negative balance",
        )
    entry = CreditLedgerEntry(
        id=generate_id("credit"),
        organization_id=principal.organization_id,
        client_id=client_id,
        modality_id=request.modality_id,
        entry_type=CreditEntryType.ADJUSTMENT,
        amount=request.amount,
        reason=request.reason.strip(),
        reference_key=f"manual:{request.reference_key.strip()}",
        actor_user_id=principal.user_id,
    )
    database.add(entry)
    record_audit_event(
        database,
        principal,
        action="credit.adjust",
        entity_type="credit_ledger_entry",
        entity_id=entry.id,
        detail={
            "client_id": client_id,
            "modality_id": request.modality_id,
            "amount": request.amount,
            "reason": entry.reason,
        },
    )
    _flush_or_conflict(database, "Credit adjustment reference has already been used")
    notification_location_id = _communication_location_id(database, client)
    if notification_location_id is not None:
        queue_client_account_alert(
            database,
            client=client,
            location_id=notification_location_id,
            automation_key=f"credit-adjustment:{entry.id}",
            account_update=(
                f"Your account balance was adjusted by {request.amount} credit"
                f"{'' if abs(request.amount) == 1 else 's'}."
            ),
            actor=principal.role.value,
        )
    return _client_commerce_response(database, client_id)


@router.get("/clients/{client_id}/invoices", response_model=list[InvoiceResponse])
def list_client_invoices(
    client_id: str,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMERCE_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> list[InvoiceResponse]:
    _require_client(database, client_id)
    statement = select(Invoice).where(Invoice.client_id == client_id)
    if not principal.all_locations:
        statement = statement.where(Invoice.location_id.in_(principal.location_ids))
    invoices = database.execute(statement.order_by(Invoice.created_at.desc())).scalars()
    return [get_invoice_response(database, invoice) for invoice in invoices]


@router.post("/clients/{client_id}/invoices", response_model=InvoiceResponse, status_code=201)
def create_client_invoice(
    client_id: str,
    request: InvoiceCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMERCE_SELL))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> InvoiceResponse:
    client = _require_client(database, client_id)
    require_location_access(principal, request.location_id)
    if database.get(Location, request.location_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Location not found")
    try:
        return create_invoice(database, principal, client, request)
    except BillingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/clients/{client_id}/sales", response_model=InvoiceResponse, status_code=201)
def create_client_sale(
    client_id: str,
    request: SaleCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMERCE_SELL))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> InvoiceResponse:
    client = _require_client(database, client_id)
    require_location_access(principal, request.location_id)
    try:
        return create_sale(database, principal, client, request)
    except BillingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/invoices/{invoice_id}/receipt", response_model=ReceiptResponse)
def email_invoice_receipt(
    invoice_id: str,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMERCE_SELL))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> ReceiptResponse:
    invoice = database.get(Invoice, invoice_id)
    if invoice is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invoice not found")
    require_location_access(principal, invoice.location_id)
    try:
        receipt = queue_receipt(database, principal, invoice)
    except BillingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return ReceiptResponse(
        status=receipt.status, recipient=receipt.recipient, reason=receipt.reason
    )


@router.post("/invoices/{invoice_id}/payments", response_model=InvoiceResponse, status_code=201)
def create_invoice_payment(
    invoice_id: str,
    request: PaymentCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMERCE_SELL))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> InvoiceResponse:
    invoice = database.get(Invoice, invoice_id)
    if invoice is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invoice not found")
    require_location_access(principal, invoice.location_id)
    try:
        return create_payment(database, principal, invoice, request, get_stripe_gateway()).invoice
    except BillingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except PaymentConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except PaymentProviderError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.post("/payments/demo-card/check", status_code=status.HTTP_204_NO_CONTENT)
def check_demo_card(
    card: DemoCardDetails,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMERCE_SELL))],
) -> None:
    try:
        validate_demo_card(card)
    except BillingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/payments/{payment_id}/sync", response_model=InvoiceResponse)
def sync_card_payment(
    payment_id: str,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMERCE_SELL))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> InvoiceResponse:
    payment = database.get(Payment, payment_id)
    if payment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Payment not found")
    invoice = database.get(Invoice, payment.invoice_id)
    if invoice is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invoice not found")
    require_location_access(principal, invoice.location_id)
    try:
        return sync_stripe_payment(database, principal, payment_id, get_stripe_gateway())
    except BillingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except PaymentConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except PaymentProviderError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.post("/payments/{payment_id}/refunds", response_model=InvoiceResponse, status_code=201)
def create_payment_refund(
    payment_id: str,
    request: RefundCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.PAYMENT_REFUND))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> InvoiceResponse:
    payment = database.get(Payment, payment_id)
    if payment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Payment not found")
    invoice = database.get(Invoice, payment.invoice_id)
    if invoice is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invoice not found")
    require_location_access(principal, invoice.location_id)
    try:
        return create_refund(database, principal, payment, request, get_stripe_gateway())
    except BillingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except PaymentConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except PaymentProviderError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.post("/stripe/webhook", response_model=StripeWebhookResponse)
async def process_stripe_webhook(request: Request) -> StripeWebhookResponse:
    gateway = get_stripe_gateway()
    signature = request.headers.get("Stripe-Signature", "")
    payload = await request.body()
    try:
        event = gateway.verify_webhook(payload, signature)
    except PaymentConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except PaymentProviderError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    try:
        if event.type.startswith("payment_intent."):
            payment_object = StripePaymentIntentObject.model_validate(event.data.object)
            metadata = payment_object.metadata
            record_id = metadata.get("payment_id")
        elif event.type.startswith("refund."):
            refund_object = StripeRefundObject.model_validate(event.data.object)
            metadata = refund_object.metadata
            record_id = metadata.get("refund_id")
        else:
            return StripeWebhookResponse(received=True)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid Stripe event object"
        ) from exc
    organization_id = metadata.get("organization_id")
    invoice_id = metadata.get("invoice_id")
    if not organization_id or not invoice_id or not record_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Stripe event is missing required Auvora metadata",
        )

    database = database_context.SessionLocal()
    try:
        organization = database.get(Organization, organization_id)
        if organization is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="Stripe organization not found"
            )
        if event.account and event.account != organization.stripe_account_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Stripe event account does not match the studio",
            )
        bind_session_to_organization(database, organization_id)
        duplicate = database.execute(
            select(FinancialEvent.id).where(FinancialEvent.provider_event_id == event.id)
        ).scalar_one_or_none()
        if duplicate is not None:
            return StripeWebhookResponse(received=True)
        try:
            if event.type.startswith("payment_intent."):
                payment_object = StripePaymentIntentObject.model_validate(event.data.object)
                payment = database.execute(
                    select(Payment).where(Payment.id == record_id).with_for_update()
                ).scalar_one_or_none()
                if (
                    payment is None
                    or payment.invoice_id != invoice_id
                    or payment.provider_payment_id != payment_object.id
                ):
                    raise BillingError(404, "Stripe payment record not found")
                invoice = database.get(Invoice, payment.invoice_id)
                if invoice is None:
                    raise BillingError(404, "Stripe invoice record not found")
                if (
                    payment_object.amount != payment.amount_cents
                    or payment_object.currency.lower() != invoice.currency
                ):
                    raise BillingError(
                        409, "Stripe payment total or currency does not match invoice"
                    )
                if (
                    event.type == "payment_intent.succeeded"
                    and payment_object.amount_received != payment.amount_cents
                ):
                    raise BillingError(409, "Stripe received amount does not match payment")
                if event.type == "payment_intent.succeeded":
                    mark_payment_succeeded(
                        database, payment, provider_event_id=event.id, principal=None
                    )
                elif event.type == "payment_intent.canceled":
                    mark_payment_canceled(
                        database, payment, provider_event_id=event.id, principal=None
                    )
                elif event.type == "payment_intent.payment_failed":
                    failure_message = "Stripe payment failed"
                    if payment_object.last_payment_error is not None:
                        message = payment_object.last_payment_error.get("message")
                        if isinstance(message, str):
                            failure_message = message
                    mark_payment_failed(
                        database,
                        payment,
                        failure_message=failure_message,
                        provider_event_id=event.id,
                        principal=None,
                    )
            else:
                refund_object = StripeRefundObject.model_validate(event.data.object)
                refund = database.execute(
                    select(Refund).where(Refund.id == record_id).with_for_update()
                ).scalar_one_or_none()
                if (
                    refund is None
                    or refund.invoice_id != invoice_id
                    or refund.provider_refund_id != refund_object.id
                ):
                    raise BillingError(404, "Stripe refund record not found")
                invoice = database.get(Invoice, refund.invoice_id)
                if invoice is None:
                    raise BillingError(404, "Stripe invoice record not found")
                if (
                    refund_object.amount != refund.amount_cents
                    or refund_object.currency.lower() != invoice.currency
                ):
                    raise BillingError(
                        409, "Stripe refund total or currency does not match invoice"
                    )
                if refund_object.status == "succeeded":
                    mark_refund_succeeded(
                        database, refund, provider_event_id=event.id, principal=None
                    )
                elif refund_object.status in {"failed", "canceled"}:
                    mark_refund_failed(
                        database,
                        refund,
                        failure_message="Stripe refund failed",
                        provider_event_id=event.id,
                        principal=None,
                    )
        except BillingError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        database.commit()
    except Exception:
        database.rollback()
        raise
    finally:
        database.close()
    return StripeWebhookResponse(received=True)


@router.get("/form-templates", response_model=list[FormTemplateResponse])
def list_form_templates(
    principal: Annotated[Principal, Depends(require_permission(Permission.FORM_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
    location_id: Annotated[str | None, Query()] = None,
    modality_id: Annotated[str | None, Query()] = None,
    include_inactive: Annotated[bool, Query()] = False,
) -> list[FormTemplateResponse]:
    statement = select(FormTemplate).order_by(FormTemplate.name, FormTemplate.version.desc())
    if not include_inactive:
        statement = statement.where(FormTemplate.active.is_(True))
    if location_id is not None:
        require_location_access(principal, location_id)
        statement = statement.where(
            or_(FormTemplate.location_id.is_(None), FormTemplate.location_id == location_id)
        )
    elif not principal.all_locations:
        statement = statement.where(
            or_(
                FormTemplate.location_id.is_(None),
                FormTemplate.location_id.in_(principal.location_ids),
            )
        )
    if modality_id is not None:
        _require_modality(database, modality_id)
        statement = statement.where(
            or_(FormTemplate.modality_id.is_(None), FormTemplate.modality_id == modality_id)
        )
    return [_form_template_response(template) for template in database.execute(statement).scalars()]


@router.post("/form-templates", response_model=FormTemplateResponse, status_code=201)
def create_form_template(
    request: FormTemplateCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.FORM_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> FormTemplateResponse:
    if request.location_id is not None:
        _require_location(database, principal, request.location_id)
    if request.modality_id is not None:
        _require_modality(database, request.modality_id)
    if request.kind is FormKind.PURCHASE_AGREEMENT and request.questions:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, AGREEMENT_QUESTIONS)
    current_version = database.execute(
        select(func.max(FormTemplate.version)).where(FormTemplate.name == request.name.strip())
    ).scalar_one()
    if current_version is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A form with this name already exists; revise the existing template",
        )
    template = FormTemplate(
        id=generate_id("form_template"),
        organization_id=principal.organization_id,
        location_id=request.location_id,
        modality_id=request.modality_id,
        name=request.name.strip(),
        kind=request.kind,
        version=1,
        body=request.body.strip(),
        questions=json.dumps(
            [question.model_dump(mode="json") for question in request.questions],
            separators=(",", ":"),
        ),
        requires_signature=request.requires_signature,
        required_before_booking=request.required_before_booking,
        valid_for_days=request.valid_for_days,
    )
    database.add(template)
    record_audit_event(
        database,
        principal,
        action="form_template.create",
        entity_type="form_template",
        entity_id=template.id,
        detail={"kind": template.kind.value, "version": template.version},
    )
    _flush_or_conflict(database, "A form with this name and version already exists")
    return _form_template_response(template)


@router.patch("/form-templates/{template_id}", response_model=FormTemplateResponse)
def update_form_template(
    template_id: str,
    request: FormTemplateUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.FORM_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> FormTemplateResponse:
    template = database.get(FormTemplate, template_id)
    if template is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Form template not found")
    if template.location_id is not None:
        require_location_access(principal, template.location_id)
    fields = request.model_fields_set
    if template.kind is FormKind.PURCHASE_AGREEMENT and request.questions:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, AGREEMENT_QUESTIONS)
    if fields == {"active"} and request.active is not None:
        template.active = request.active
        revised = template
    else:
        template.active = False
        for sibling in database.execute(
            select(FormTemplate).where(
                FormTemplate.name == template.name, FormTemplate.active.is_(True)
            )
        ).scalars():
            sibling.active = False
        latest_version = database.execute(
            select(func.max(FormTemplate.version)).where(FormTemplate.name == template.name)
        ).scalar_one()
        revised = FormTemplate(
            id=generate_id("form_template"),
            organization_id=principal.organization_id,
            location_id=template.location_id,
            modality_id=template.modality_id,
            name=template.name,
            kind=template.kind,
            version=(latest_version or template.version) + 1,
            body=request.body.strip() if request.body is not None else template.body,
            questions=(
                json.dumps(
                    [question.model_dump(mode="json") for question in request.questions],
                    separators=(",", ":"),
                )
                if request.questions is not None
                else template.questions
            ),
            requires_signature=(
                request.requires_signature
                if request.requires_signature is not None
                else template.requires_signature
            ),
            required_before_booking=(
                request.required_before_booking
                if request.required_before_booking is not None
                else template.required_before_booking
            ),
            valid_for_days=(
                request.valid_for_days if "valid_for_days" in fields else template.valid_for_days
            ),
            active=request.active if request.active is not None else True,
        )
        database.add(revised)
    record_audit_event(
        database,
        principal,
        action="form_template.update",
        entity_type="form_template",
        entity_id=revised.id,
        detail={"fields": sorted(fields), "version": revised.version},
    )
    _flush_or_conflict(database, "A form with this name and version already exists")
    return _form_template_response(revised)


@router.get("/clients/{client_id}/safety", response_model=ClientSafetyResponse)
def get_client_safety(
    client_id: str,
    principal: Annotated[Principal, Depends(require_permission(Permission.SAFETY_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> ClientSafetyResponse:
    _require_client(database, client_id)
    template_statement = select(FormTemplate).where(FormTemplate.active.is_(True))
    if not principal.all_locations:
        template_statement = template_statement.where(
            or_(
                FormTemplate.location_id.is_(None),
                FormTemplate.location_id.in_(principal.location_ids),
            )
        )
    templates = list(database.execute(template_statement.order_by(FormTemplate.name)).scalars())
    visible_template_ids = [template.id for template in templates]
    submissions = list(
        database.execute(
            select(ClientFormSubmission)
            .where(
                ClientFormSubmission.client_id == client_id,
                ClientFormSubmission.template_id.in_(visible_template_ids),
            )
            .order_by(ClientFormSubmission.submitted_at.desc())
        ).scalars()
    )
    flags = list(
        database.execute(
            select(ClientSafetyFlag)
            .where(ClientSafetyFlag.client_id == client_id)
            .order_by(ClientSafetyFlag.active.desc(), ClientSafetyFlag.created_at.desc())
        ).scalars()
    )
    return ClientSafetyResponse(
        templates=[_form_template_response(template) for template in templates],
        submissions=[_form_submission_response(submission) for submission in submissions],
        flags=[SafetyFlagResponse.model_validate(flag) for flag in flags],
    )


@router.post(
    "/clients/{client_id}/form-submissions",
    response_model=FormSubmissionResponse,
    status_code=201,
)
def create_form_submission(
    client_id: str,
    request: FormSubmissionCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.FORM_SUBMIT))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> FormSubmissionResponse:
    _require_client(database, client_id)
    template = database.get(FormTemplate, request.template_id)
    if template is None or not template.active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Form template not found")
    if template.location_id is not None:
        require_location_access(principal, template.location_id)
    questions = QUESTION_ADAPTER.validate_json(template.questions)
    missing_keys = [
        question.key
        for question in questions
        if question.required and question.key not in request.responses
    ]
    if missing_keys:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Missing required responses: " + ", ".join(missing_keys),
        )
    question_by_key = {question.key: question for question in questions}
    unknown_keys = sorted(set(request.responses) - set(question_by_key))
    if unknown_keys:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unknown form responses: " + ", ".join(unknown_keys),
        )
    invalid_keys = []
    for key, value in request.responses.items():
        question = question_by_key[key]
        if question.type == "boolean":
            if not isinstance(value, bool):
                invalid_keys.append(key)
        elif not isinstance(value, str) or (question.required and not value.strip()):
            invalid_keys.append(key)
    if invalid_keys:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid form responses: " + ", ".join(invalid_keys),
        )
    declined_required_keys = [
        question.key
        for question in questions
        if question.required
        and question.type == "boolean"
        and request.responses.get(question.key) is False
    ]
    if template.kind == FormKind.LIABILITY_WAIVER and declined_required_keys:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Required waiver acknowledgements must be accepted",
        )
    if template.requires_signature and not request.signed_name.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="A signature is required",
        )
    if request.appointment_id is not None:
        appointment = database.get(Appointment, request.appointment_id)
        if appointment is None or appointment.client_id != client_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Appointment not found",
            )
        require_location_access(principal, appointment.location_id)
        service = database.get(Service, appointment.service_id)
        assert service is not None
        if template.location_id not in (
            None,
            appointment.location_id,
        ) or template.modality_id not in (
            None,
            service.modality_id,
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Form does not apply to this appointment",
            )

    submitted_at = datetime.now(timezone.utc)
    submission = ClientFormSubmission(
        id=generate_id("form_submission"),
        organization_id=principal.organization_id,
        client_id=client_id,
        template_id=template.id,
        appointment_id=request.appointment_id,
        template_version=template.version,
        status=(
            FormSubmissionStatus.REVIEW_REQUIRED
            if template.kind in {FormKind.READINESS, FormKind.SAFETY_SCREENING}
            and (template.kind == FormKind.SAFETY_SCREENING or declined_required_keys)
            else FormSubmissionStatus.COMPLETE
        ),
        responses=json.dumps(request.responses, separators=(",", ":"), sort_keys=True),
        signed_name=request.signed_name.strip(),
        signed_at=submitted_at if request.signed_name.strip() else None,
        expires_at=(
            submitted_at + timedelta(days=template.valid_for_days)
            if template.valid_for_days is not None
            else None
        ),
        submitted_at=submitted_at,
    )
    database.add(submission)
    record_audit_event(
        database,
        principal,
        action="form_submission.create",
        entity_type="form_submission",
        entity_id=submission.id,
        detail={"client_id": client_id, "template_id": template.id},
    )
    database.flush()
    return _form_submission_response(submission)


@router.patch(
    "/form-submissions/{submission_id}/review",
    response_model=FormSubmissionResponse,
)
def review_form_submission(
    submission_id: str,
    request: FormSubmissionReview,
    principal: Annotated[Principal, Depends(require_permission(Permission.SAFETY_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> FormSubmissionResponse:
    if request.status not in {
        FormSubmissionStatus.APPROVED,
        FormSubmissionStatus.REJECTED,
    }:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Review status must be approved or rejected",
        )
    submission = database.get(ClientFormSubmission, submission_id)
    if submission is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Submission not found")
    if submission.status != FormSubmissionStatus.REVIEW_REQUIRED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Submission is not awaiting review",
        )
    template = database.get(FormTemplate, submission.template_id)
    assert template is not None
    if template.location_id is not None:
        require_location_access(principal, template.location_id)
    submission.status = request.status
    submission.review_notes = request.review_notes.strip()
    submission.reviewed_by_user_id = principal.user_id
    submission.reviewed_at = datetime.now(timezone.utc)
    record_audit_event(
        database,
        principal,
        action="form_submission.review",
        entity_type="form_submission",
        entity_id=submission.id,
        detail={"status": submission.status.value},
    )
    database.flush()
    return _form_submission_response(submission)


@router.post(
    "/clients/{client_id}/safety-flags",
    response_model=SafetyFlagResponse,
    status_code=201,
)
def create_safety_flag(
    client_id: str,
    request: SafetyFlagCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.SAFETY_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> ClientSafetyFlag:
    _require_client(database, client_id)
    if request.modality_id is not None:
        _require_modality(database, request.modality_id)
    flag = ClientSafetyFlag(
        id=generate_id("safety_flag"),
        organization_id=principal.organization_id,
        client_id=client_id,
        modality_id=request.modality_id,
        severity=request.severity,
        reason=request.reason.strip(),
        expires_at=request.expires_at,
        created_by_user_id=principal.user_id,
    )
    database.add(flag)
    record_audit_event(
        database,
        principal,
        action="safety_flag.create",
        entity_type="safety_flag",
        entity_id=flag.id,
        detail={"client_id": client_id, "severity": flag.severity.value},
    )
    database.flush()
    return flag


@router.patch("/safety-flags/{flag_id}", response_model=SafetyFlagResponse)
def update_safety_flag(
    flag_id: str,
    request: SafetyFlagUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.SAFETY_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> ClientSafetyFlag:
    flag = database.get(ClientSafetyFlag, flag_id)
    if flag is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Safety flag not found")
    fields = request.model_fields_set
    if request.active is not None:
        flag.active = request.active
    if request.severity is not None:
        flag.severity = request.severity
    if request.reason is not None:
        flag.reason = request.reason.strip()
    if "expires_at" in fields:
        flag.expires_at = request.expires_at
    record_audit_event(
        database,
        principal,
        action="safety_flag.update",
        entity_type="safety_flag",
        entity_id=flag.id,
        detail={"fields": sorted(fields), "active": flag.active},
    )
    database.flush()
    return flag


@router.get(
    "/clients/{client_id}/eligibility",
    response_model=EligibilityResponse,
)
def get_client_eligibility(
    client_id: str,
    service_id: Annotated[str, Query()],
    principal: Annotated[Principal, Depends(require_permission(Permission.SAFETY_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> EligibilityResponse:
    client = _require_client(database, client_id)
    service = database.get(Service, service_id)
    if service is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Service not found")
    require_location_access(principal, service.location_id)
    return evaluate_client_eligibility(database, client, service)


@router.get("/availability", response_model=AvailabilityResponse)
def availability(
    principal: Annotated[Principal, Depends(require_permission(Permission.APPOINTMENT_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
    location_id: Annotated[str, Query()],
    service_id: Annotated[str, Query()],
    booking_date: Annotated[date, Query(alias="date")],
) -> AvailabilityResponse:
    return list_availability(
        database,
        principal,
        location_id=location_id,
        service_id=service_id,
        booking_date=booking_date,
    )


@router.get("/appointments", response_model=list[AppointmentResponse])
def list_appointments(
    principal: Annotated[Principal, Depends(require_permission(Permission.APPOINTMENT_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
    location_id: Annotated[str | None, Query()] = None,
    starts_after: Annotated[datetime | None, Query()] = None,
) -> list[Appointment]:
    statement = select(Appointment).order_by(Appointment.starts_at)
    if location_id is not None:
        require_location_access(principal, location_id)
        statement = statement.where(Appointment.location_id == location_id)
    elif not principal.all_locations:
        statement = statement.where(Appointment.location_id.in_(principal.location_ids))
    if starts_after is not None:
        statement = statement.where(Appointment.starts_at >= starts_after)
    return list(database.execute(statement).scalars())


@router.post("/appointments", response_model=AppointmentResponse, status_code=201)
def book_appointment(
    request: AppointmentCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.APPOINTMENT_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> Appointment:
    return create_appointment(database, principal, request)


@router.patch("/appointments/{appointment_id}/staff", response_model=AppointmentResponse)
def assign_appointment_staff(
    appointment_id: str,
    request: AppointmentStaffUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.APPOINTMENT_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> Appointment:
    appointment = database.get(Appointment, appointment_id)
    if appointment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Appointment not found")
    require_location_access(principal, appointment.location_id)
    if request.staff_user_id:
        validate_staff(
            database, principal.organization_id, appointment.location_id, request.staff_user_id
        )
    appointment.staff_user_id = request.staff_user_id or None
    record_audit_event(
        database,
        principal,
        action="appointment.staff_assign",
        entity_type="appointment",
        entity_id=appointment.id,
        detail={"staff_user_id": appointment.staff_user_id},
    )
    database.flush()
    return appointment


@router.patch("/appointments/{appointment_id}/status", response_model=AppointmentResponse)
def update_appointment_status(
    appointment_id: str,
    request: AppointmentStatusUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.APPOINTMENT_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> Appointment:
    appointment = database.get(Appointment, appointment_id)
    if appointment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Appointment not found")
    require_location_access(principal, appointment.location_id)
    if request.status == appointment.status:
        return appointment
    allowed_targets = APPOINTMENT_TRANSITIONS.get(appointment.status, frozenset())
    if request.status not in allowed_targets:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Cannot move appointment from {appointment.status.value} to {request.status.value}"
            ),
        )
    can_manage = principal.has_permission(Permission.APPOINTMENT_MANAGE)
    can_service = principal.has_permission(Permission.APPOINTMENT_SERVICE)
    if not can_manage and not (can_service and request.status in SERVICE_WORKFLOW_STATUSES):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Role cannot perform this appointment transition",
        )

    previous_status = appointment.status
    if (
        appointment.status == AppointmentStatus.TURNAROUND_REQUIRED
        and request.status == AppointmentStatus.COMPLETED
    ):
        require_turnaround_complete(database, appointment)
    appointment.status = request.status
    if request.status == AppointmentStatus.TURNAROUND_REQUIRED:
        create_turnaround_tasks(database, principal, appointment)
    if request.status in RELEASE_RESERVATION_STATUSES:
        reservations = list(
            database.execute(
                select(AppointmentResource).where(
                    AppointmentResource.appointment_id == appointment.id
                )
            ).scalars()
        )
        for reservation in reservations:
            database.delete(reservation)
    record_audit_event(
        database,
        principal,
        action="appointment.status.update",
        entity_type="appointment",
        entity_id=appointment.id,
        detail={"from": previous_status.value, "to": appointment.status.value},
    )
    if request.status in {
        AppointmentStatus.CANCELED,
        AppointmentStatus.LATE_CANCELED,
    }:
        queue_appointment_notifications(
            database,
            appointment=appointment,
            kind=CommunicationKind.APPOINTMENT_CANCELLATION,
            key_suffix=f"cancellation:{request.status.value}",
            actor=principal.role.value,
        )
    elif request.status == AppointmentStatus.COMPLETED:
        queue_appointment_notifications(
            database,
            appointment=appointment,
            kind=CommunicationKind.POST_VISIT,
            key_suffix="post-visit",
            actor=principal.role.value,
        )
    database.flush()
    return appointment


def _staff_names(database: TenantSession, appointments: list[Appointment]) -> dict[str, str]:
    names: dict[str, str] = {}
    for user_id in {item.staff_user_id for item in appointments if item.staff_user_id}:
        name = staff_pay.staff_name(database, user_id)
        if name:
            names[user_id] = name
    return names


@router.get("/dashboard", response_model=DashboardResponse)
def dashboard(
    principal: Annotated[Principal, Depends(require_permission(Permission.REPORT_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> DashboardResponse:
    now = datetime.now(timezone.utc)
    organization = database.get(Organization, principal.organization_id)
    assert organization is not None

    location_filter = () if principal.all_locations else (Location.id.in_(principal.location_ids),)
    location_count = (
        database.scalar(
            select(func.count(Location.id)).where(Location.active.is_(True), *location_filter)
        )
        or 0
    )

    appointment_filter = (
        Appointment.status.notin_(TERMINAL_APPOINTMENT_STATUSES),
        *(
            ()
            if principal.all_locations
            else (Appointment.location_id.in_(principal.location_ids),)
        ),
    )
    upcoming = list(
        database.execute(
            select(Appointment)
            .where(Appointment.starts_at >= now, *appointment_filter)
            .order_by(Appointment.starts_at)
            .limit(6)
        ).scalars()
    )
    upcoming_count = (
        database.scalar(
            select(func.count(Appointment.id)).where(
                Appointment.starts_at >= now, *appointment_filter
            )
        )
        or 0
    )
    client_count = database.scalar(select(func.count(Client.id))) or 0

    resource_filter = (
        () if principal.all_locations else (Resource.location_id.in_(principal.location_ids),)
    )
    attention = list(
        database.execute(
            select(Resource)
            .where(Resource.status != ResourceStatus.AVAILABLE, *resource_filter)
            .order_by(Resource.name)
            .limit(6)
        ).scalars()
    )
    available_resources = (
        database.scalar(
            select(func.count(Resource.id)).where(
                Resource.status == ResourceStatus.AVAILABLE, *resource_filter
            )
        )
        or 0
    )

    return DashboardResponse(
        studio_name=organization.name,
        location_count=location_count,
        metrics=[
            DashboardMetric(
                label="Upcoming sessions", value=upcoming_count, detail="Booked sessions ahead"
            ),
            DashboardMetric(
                label="Active clients", value=client_count, detail="Across the organization"
            ),
            DashboardMetric(
                label="Resources ready",
                value=available_resources,
                detail="Rooms and equipment available",
            ),
            DashboardMetric(
                label="Needs attention",
                value=len(attention),
                detail="Maintenance or turnaround required",
            ),
        ],
        upcoming=upcoming,
        resource_attention=attention,
        staff_names=_staff_names(database, upcoming),
    )
