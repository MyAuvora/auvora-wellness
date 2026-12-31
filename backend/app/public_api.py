"""Anonymous, tenant-resolved catalog, availability, and booking APIs."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .availability import list_public_availability
from .booking import create_customer_appointment
from .customer_forms import (
    QUESTION_ADAPTER,
    applicable_booking_forms,
    create_customer_form_submission,
    has_valid_submission,
)
from .database import SessionLocal, TenantSession, bind_session_to_organization
from .eligibility import evaluate_client_eligibility
from .models import (
    Appointment,
    AppointmentStatus,
    Client,
    ClientStatus,
    FormSubmissionStatus,
    FormTemplate,
    Location,
    LocationHours,
    MembershipPlan,
    Modality,
    Organization,
    PackageOffer,
    Service,
    generate_id,
)
from .schemas import (
    AppointmentCreate,
    AppointmentResponse,
    AvailabilityResponse,
    PublicBookingCreate,
    PublicBookingResponse,
    PublicCommerceCatalogResponse,
    PublicFormTemplateResponse,
    PublicLocationHoursResponse,
    PublicLocationResponse,
    PublicMembershipPlanResponse,
    PublicModalityResponse,
    PublicPackageOfferResponse,
    PublicServiceResponse,
    PublicStudioResponse,
)

router = APIRouter(prefix="/api/public/v1", tags=["public-booking"])


@dataclass(frozen=True)
class PublicTenantContext:
    organization: Organization
    session: TenantSession


def get_public_tenant(organization_slug: str) -> Iterator[PublicTenantContext]:
    session = SessionLocal()
    try:
        organization = session.execute(
            select(Organization).where(
                Organization.slug == organization_slug,
                Organization.active.is_(True),
            )
        ).scalar_one_or_none()
        if organization is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Studio not found")
        bind_session_to_organization(session, organization.id)
        yield PublicTenantContext(organization=organization, session=session)
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _form_response(template: FormTemplate) -> PublicFormTemplateResponse:
    return PublicFormTemplateResponse(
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
    )


def _normalize_email(value: str) -> str:
    email = value.strip().lower()
    local, separator, domain = email.partition("@")
    if not separator or not local or "." not in domain:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Enter a valid email address",
        )
    return email


def _booking_response(appointment: AppointmentResponse) -> PublicBookingResponse:
    if appointment.status == AppointmentStatus.HELD:
        return PublicBookingResponse(
            appointment=appointment,
            outcome="pending_review",
            message="Your time is reserved while the studio reviews your readiness form.",
        )
    return PublicBookingResponse(
        appointment=appointment,
        outcome="confirmed",
        message="Your recovery session is confirmed.",
    )


@router.get("/{organization_slug}", response_model=PublicStudioResponse)
def get_public_studio(
    context: Annotated[PublicTenantContext, Depends(get_public_tenant)],
) -> PublicStudioResponse:
    session = context.session
    locations = list(
        session.execute(
            select(Location).where(Location.active.is_(True)).order_by(Location.name)
        ).scalars()
    )
    location_ids = [location.id for location in locations]
    location_hours = list(
        session.execute(
            select(LocationHours)
            .where(LocationHours.location_id.in_(location_ids))
            .order_by(LocationHours.location_id, LocationHours.day_of_week)
        ).scalars()
    )
    hours_by_location = {
        location_id: [
            PublicLocationHoursResponse(
                day_of_week=hours.day_of_week,
                opens_at=hours.opens_at,
                closes_at=hours.closes_at,
                closed=hours.closed,
            )
            for hours in location_hours
            if hours.location_id == location_id
        ]
        for location_id in location_ids
    }
    modalities = list(
        session.execute(
            select(Modality).where(Modality.active.is_(True)).order_by(Modality.name)
        ).scalars()
    )
    services = list(
        session.execute(
            select(Service)
            .where(
                Service.active.is_(True),
                Service.location_id.in_(location_ids),
            )
            .order_by(Service.name)
        ).scalars()
    )
    forms = list(
        session.execute(
            select(FormTemplate)
            .where(
                FormTemplate.active.is_(True),
                FormTemplate.required_before_booking.is_(True),
            )
            .order_by(FormTemplate.name)
        ).scalars()
    )
    membership_plans = list(
        session.execute(
            select(MembershipPlan)
            .where(MembershipPlan.active.is_(True))
            .order_by(MembershipPlan.name)
        ).scalars()
    )
    package_offers = list(
        session.execute(
            select(PackageOffer).where(PackageOffer.active.is_(True)).order_by(PackageOffer.name)
        ).scalars()
    )
    return PublicStudioResponse(
        name=context.organization.name,
        slug=context.organization.slug,
        descriptor=context.organization.descriptor,
        locations=[
            PublicLocationResponse(
                id=location.id,
                name=location.name,
                slug=location.slug,
                timezone=location.timezone,
                city=location.city,
                region=location.region,
                phone=location.phone,
                hours=hours_by_location[location.id],
            )
            for location in locations
        ],
        modalities=[
            PublicModalityResponse(
                id=modality.id,
                key=modality.key,
                name=modality.name,
                accent_color=modality.accent_color,
            )
            for modality in modalities
        ],
        services=[
            PublicServiceResponse(
                id=service.id,
                location_id=service.location_id,
                modality_id=service.modality_id,
                name=service.name,
                description=service.description,
                duration_minutes=service.duration_minutes,
                price_cents=service.price_cents,
            )
            for service in services
        ],
        forms=[_form_response(template) for template in forms],
        commerce=PublicCommerceCatalogResponse(
            membership_plans=[
                PublicMembershipPlanResponse(
                    id=plan.id,
                    modality_id=plan.modality_id,
                    name=plan.name,
                    description=plan.description,
                    price_cents=plan.price_cents,
                    billing_interval=plan.billing_interval,
                    included_credits=plan.included_credits,
                )
                for plan in membership_plans
            ],
            package_offers=[
                PublicPackageOfferResponse(
                    id=offer.id,
                    modality_id=offer.modality_id,
                    name=offer.name,
                    description=offer.description,
                    price_cents=offer.price_cents,
                    included_credits=offer.included_credits,
                    valid_for_days=offer.valid_for_days,
                )
                for offer in package_offers
            ],
        ),
    )


@router.get("/{organization_slug}/availability", response_model=AvailabilityResponse)
def get_public_availability(
    location_id: str,
    service_id: str,
    booking_date: Annotated[date, Query(alias="date")],
    context: Annotated[PublicTenantContext, Depends(get_public_tenant)],
) -> AvailabilityResponse:
    return list_public_availability(
        context.session,
        location_id=location_id,
        service_id=service_id,
        booking_date=booking_date,
    )


@router.post(
    "/{organization_slug}/bookings",
    response_model=PublicBookingResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_public_booking(
    request: PublicBookingCreate,
    context: Annotated[PublicTenantContext, Depends(get_public_tenant)],
) -> PublicBookingResponse:
    session = context.session
    service = session.execute(
        select(Service).where(
            Service.id == request.service_id,
            Service.location_id == request.location_id,
            Service.active.is_(True),
        )
    ).scalar_one_or_none()
    location = session.execute(
        select(Location).where(
            Location.id == request.location_id,
            Location.active.is_(True),
        )
    ).scalar_one_or_none()
    if service is None or location is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Active service and location not found",
        )
    email = _normalize_email(request.contact.email)
    client = session.execute(select(Client).where(Client.email == email)).scalar_one_or_none()
    if client is None:
        client = Client(
            id=generate_id("client"),
            organization_id=context.organization.id,
            first_name=request.contact.first_name.strip(),
            last_name=request.contact.last_name.strip(),
            email=email,
            phone=request.contact.phone.strip(),
            postal_code=request.contact.postal_code.strip(),
            date_of_birth=request.contact.date_of_birth,
            status=ClientStatus.ACTIVE,
            home_location_id=request.location_id,
        )
        session.add(client)
        try:
            session.flush()
        except IntegrityError:
            session.rollback()
            bind_session_to_organization(session, context.organization.id)
            client = session.execute(
                select(Client).where(Client.email == email)
            ).scalar_one_or_none()
            if client is None:
                raise

    appointment_request = AppointmentCreate(
        location_id=request.location_id,
        client_id=client.id,
        service_id=request.service_id,
        resource_id=request.resource_id,
        starts_at=request.starts_at,
        notes=request.notes.strip(),
    )
    existing_appointment = session.execute(
        select(Appointment).where(
            Appointment.booking_idempotency_key == request.idempotency_key.strip()
        )
    ).scalar_one_or_none()
    if existing_appointment is not None:
        appointment = create_customer_appointment(
            session,
            organization_id=context.organization.id,
            request=appointment_request,
            appointment_status=existing_appointment.status,
            source="public",
            actor_user_id=None,
            booking_idempotency_key=request.idempotency_key.strip(),
            require_eligibility=False,
        )
        return _booking_response(AppointmentResponse.model_validate(appointment))

    required_forms = applicable_booking_forms(session, service)
    submitted_by_id = {
        submission.template_id: submission for submission in request.form_submissions
    }
    if len(submitted_by_id) != len(request.form_submissions):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Each form may only be submitted once",
        )
    expected_ids = {template.id for template in required_forms}
    unknown_ids = sorted(set(submitted_by_id) - expected_ids)
    if unknown_ids:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Form does not apply to this service: " + ", ".join(unknown_ids),
        )

    review_template_ids: set[str] = set()
    missing_template_names: list[str] = []
    for template in required_forms:
        if has_valid_submission(session, client_id=client.id, template=template):
            continue
        form_request = submitted_by_id.get(template.id)
        if form_request is None:
            missing_template_names.append(template.name)
            continue
        submission = create_customer_form_submission(
            session,
            organization_id=context.organization.id,
            client_id=client.id,
            template=template,
            request=form_request,
            actor="public",
        )
        if submission.status == FormSubmissionStatus.REVIEW_REQUIRED:
            review_template_ids.add(template.id)
    if missing_template_names:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Complete required forms: " + ", ".join(missing_template_names),
        )

    eligibility = evaluate_client_eligibility(session, client, service)
    if eligibility.eligible:
        booking_status = AppointmentStatus.CONFIRMED
    elif (
        review_template_ids
        and set(eligibility.missing_template_ids) == review_template_ids
        and len(eligibility.blocking_reasons) == len(review_template_ids)
    ):
        booking_status = AppointmentStatus.HELD
    else:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Booking requires studio assistance: " + "; ".join(eligibility.blocking_reasons),
        )

    try:
        appointment = create_customer_appointment(
            session,
            organization_id=context.organization.id,
            request=appointment_request,
            appointment_status=booking_status,
            source="public",
            actor_user_id=None,
            booking_idempotency_key=request.idempotency_key.strip(),
            require_eligibility=booking_status == AppointmentStatus.CONFIRMED,
        )
    except IntegrityError as exc:
        session.rollback()
        bind_session_to_organization(session, context.organization.id)
        concurrent_appointment = session.execute(
            select(Appointment).where(
                Appointment.booking_idempotency_key == request.idempotency_key.strip()
            )
        ).scalar_one_or_none()
        concurrent_client = session.execute(
            select(Client).where(Client.email == email)
        ).scalar_one_or_none()
        if concurrent_appointment is None or concurrent_client is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The selected time is no longer available",
            ) from exc
        concurrent_request = appointment_request.model_copy(
            update={"client_id": concurrent_client.id}
        )
        appointment = create_customer_appointment(
            session,
            organization_id=context.organization.id,
            request=concurrent_request,
            appointment_status=concurrent_appointment.status,
            source="public",
            actor_user_id=None,
            booking_idempotency_key=request.idempotency_key.strip(),
            require_eligibility=False,
        )
    return _booking_response(AppointmentResponse.model_validate(appointment))
