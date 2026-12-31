"""Seed a fictional Chiropractic & PT Wellness CRM workspace for local development."""

from datetime import datetime, time, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import SessionLocal, bind_session_to_organization
from app.models import (
    Appointment,
    AppointmentResource,
    AppointmentStatus,
    BillingInterval,
    Client,
    ClientCommunicationPreference,
    ClientFormSubmission,
    ClientMembership,
    ClientMembershipStatus,
    ClientPackage,
    ClientSafetyFlag,
    CommunicationChannel,
    CommunicationDirection,
    CommunicationKind,
    CommunicationMessage,
    CommunicationStatus,
    CommunicationTemplate,
    CommunicationThread,
    CreditEntryType,
    CreditLedgerEntry,
    FinancialEvent,
    FinancialEventSubject,
    FormKind,
    FormSubmissionStatus,
    FormTemplate,
    Invoice,
    InvoiceItemType,
    InvoiceLine,
    InvoiceStatus,
    Lead,
    Location,
    LocationHours,
    MembershipPlan,
    Modality,
    Organization,
    PackageOffer,
    Payment,
    PaymentProvider,
    PaymentStatus,
    Resource,
    ResourceKind,
    ResourceOperationTask,
    ResourceStatus,
    ResourceTaskPriority,
    ResourceTaskStatus,
    ResourceTaskType,
    SafetyFlagSeverity,
    Service,
    ServiceResource,
)

ORGANIZATION_ID = "org_wellness_demo"
DEMO_LOCATION_ID = "loc_unwind_tampa"


def seed_communication_records(session: Session) -> None:
    now = datetime.now(timezone.utc)
    templates = (
        CommunicationTemplate(
            id="template_confirmation_email",
            organization_id=ORGANIZATION_ID,
            key="appointment_confirmation",
            name="Visit confirmation email",
            channel=CommunicationChannel.EMAIL,
            kind=CommunicationKind.APPOINTMENT_CONFIRMATION,
            subject="Your {{studio_name}} visit is confirmed",
            body=(
                "Hi {{client_first_name}}, your {{service_name}} visit is confirmed for "
                "{{appointment_start}} at {{location_name}}."
            ),
        ),
        CommunicationTemplate(
            id="template_confirmation_sms",
            organization_id=ORGANIZATION_ID,
            key="appointment_confirmation",
            name="Visit confirmation SMS",
            channel=CommunicationChannel.SMS,
            kind=CommunicationKind.APPOINTMENT_CONFIRMATION,
            subject="",
            body=(
                "{{studio_name}}: Your {{service_name}} visit is confirmed for "
                "{{appointment_start}}."
            ),
        ),
        CommunicationTemplate(
            id="template_reminder_email",
            organization_id=ORGANIZATION_ID,
            key="appointment_reminder",
            name="24-hour reminder email",
            channel=CommunicationChannel.EMAIL,
            kind=CommunicationKind.APPOINTMENT_REMINDER,
            subject="Your clinic visit is tomorrow",
            body=(
                "Hi {{client_first_name}}, we look forward to seeing you for "
                "{{service_name}} at {{appointment_start}}."
            ),
        ),
        CommunicationTemplate(
            id="template_post_visit_sms",
            organization_id=ORGANIZATION_ID,
            key="post_visit",
            name="Post-visit SMS",
            channel=CommunicationChannel.SMS,
            kind=CommunicationKind.POST_VISIT,
            subject="",
            body=(
                "Thanks for visiting {{studio_name}}, {{client_first_name}}. "
                "Let us know if you have any questions about your care plan."
            ),
        ),
    )
    for template in templates:
        if session.get(CommunicationTemplate, template.id) is None:
            session.add(template)

    preferences = (
        ClientCommunicationPreference(
            id="comm_pref_maya",
            organization_id=ORGANIZATION_ID,
            client_id="client_maya",
            email_enabled=True,
            sms_enabled=True,
            marketing_email_opt_in=True,
            marketing_sms_opt_in=False,
        ),
        ClientCommunicationPreference(
            id="comm_pref_jordan",
            organization_id=ORGANIZATION_ID,
            client_id="client_jordan",
            email_enabled=True,
            sms_enabled=False,
        ),
    )
    for preference in preferences:
        if session.get(ClientCommunicationPreference, preference.id) is None:
            session.add(preference)
    session.flush()

    maya_thread = session.get(CommunicationThread, "thread_maya")
    if maya_thread is None:
        maya_thread = CommunicationThread(
            id="thread_maya",
            organization_id=ORGANIZATION_ID,
            client_id="client_maya",
            location_id=DEMO_LOCATION_ID,
            subject="Maya Brooks",
            unread_count=1,
            last_message_at=now - timedelta(minutes=18),
        )
        session.add(maya_thread)
        session.flush()
        session.add_all(
            [
                CommunicationMessage(
                    id="message_maya_reminder",
                    organization_id=ORGANIZATION_ID,
                    thread_id=maya_thread.id,
                    client_id="client_maya",
                    direction=CommunicationDirection.OUTBOUND,
                    channel=CommunicationChannel.EMAIL,
                    kind=CommunicationKind.APPOINTMENT_REMINDER,
                    status=CommunicationStatus.SENT,
                    subject="Your clinic visit is tomorrow",
                    body=(
                        "Hi Maya, we look forward to seeing you tomorrow at "
                        "Unwind Chiropractic & Wellness."
                    ),
                    recipient="maya.brooks@example.invalid",
                    scheduled_for=now - timedelta(hours=1),
                    sent_at=now - timedelta(hours=1),
                    provider_message_id="local:demo-maya-reminder",
                    attempt_count=1,
                    created_at=now - timedelta(hours=1),
                ),
                CommunicationMessage(
                    id="message_maya_reply",
                    organization_id=ORGANIZATION_ID,
                    thread_id=maya_thread.id,
                    client_id="client_maya",
                    direction=CommunicationDirection.INBOUND,
                    channel=CommunicationChannel.EMAIL,
                    kind=CommunicationKind.MANUAL,
                    status=CommunicationStatus.DELIVERED,
                    subject="Re: Your clinic visit is tomorrow",
                    body="Thank you. I will be there a few minutes early.",
                    recipient="maya.brooks@example.invalid",
                    scheduled_for=now - timedelta(minutes=18),
                    sent_at=now - timedelta(minutes=18),
                    delivered_at=now - timedelta(minutes=18),
                    attempt_count=1,
                    created_at=now - timedelta(minutes=18),
                ),
            ]
        )

    jordan_thread = session.get(CommunicationThread, "thread_jordan")
    if jordan_thread is None:
        jordan_thread = CommunicationThread(
            id="thread_jordan",
            organization_id=ORGANIZATION_ID,
            client_id="client_jordan",
            location_id=DEMO_LOCATION_ID,
            subject="Jordan Lee",
            last_message_at=now - timedelta(minutes=42),
        )
        session.add(jordan_thread)
        session.flush()
        session.add(
            CommunicationMessage(
                id="message_jordan_failed",
                organization_id=ORGANIZATION_ID,
                thread_id=jordan_thread.id,
                client_id="client_jordan",
                direction=CommunicationDirection.OUTBOUND,
                channel=CommunicationChannel.EMAIL,
                kind=CommunicationKind.CREDIT_ALERT,
                status=CommunicationStatus.FAILED,
                subject="Your Unwind Chiropractic & Wellness care plan was updated",
                body="Hi Jordan, four physical therapy visit credits were added to your account.",
                recipient="jordan.lee@example.invalid",
                scheduled_for=now - timedelta(minutes=42),
                attempt_count=1,
                last_error="Demo provider timeout",
                created_at=now - timedelta(minutes=42),
            )
        )


def seed_resource_operation_tasks(session: Session) -> None:
    now = datetime.now(timezone.utc)
    tasks = (
        ResourceOperationTask(
            id="task_decomp_calibration",
            organization_id=ORGANIZATION_ID,
            location_id=DEMO_LOCATION_ID,
            resource_id="res_decomp_one",
            task_type=ResourceTaskType.MAINTENANCE,
            status=ResourceTaskStatus.OPEN,
            priority=ResourceTaskPriority.CRITICAL,
            title="Calibrate spinal decompression tension sensor",
            instructions="Verify load-cell reading within safe bounds before reopening the table.",
            due_at=now + timedelta(minutes=45),
            blocks_booking=True,
            measurement_label="Tension calibration",
            measurement_unit="lbs",
            acceptable_min=20,
            acceptable_max=100,
        ),
        ResourceOperationTask(
            id="task_adj_room_cleaning",
            organization_id=ORGANIZATION_ID,
            location_id=DEMO_LOCATION_ID,
            resource_id="res_adj_one",
            task_type=ResourceTaskType.CLEANING,
            status=ResourceTaskStatus.IN_PROGRESS,
            priority=ResourceTaskPriority.HIGH,
            title="Sanitize adjustment table and headrest",
            instructions="Wipe down vinyl surfaces and restock headrest paper.",
            due_at=now + timedelta(hours=3),
            blocks_booking=False,
            started_at=now,
        ),
        ResourceOperationTask(
            id="task_pt_bay_inspection",
            organization_id=ORGANIZATION_ID,
            location_id=DEMO_LOCATION_ID,
            resource_id="res_pt_bay_one",
            task_type=ResourceTaskType.INSPECTION,
            status=ResourceTaskStatus.COMPLETED,
            priority=ResourceTaskPriority.ROUTINE,
            title="Opening rehab equipment safety check",
            instructions="Inspect resistance bands, pulleys, and treatment table locks.",
            due_at=now - timedelta(hours=2),
            blocks_booking=False,
            started_at=now - timedelta(hours=2),
            completed_at=now - timedelta(hours=1, minutes=50),
            completion_notes="All rehab stations and table locks passed morning inspection.",
        ),
    )
    for task in tasks:
        if session.get(ResourceOperationTask, task.id) is None:
            session.add(task)


def seed_safety_records(session: Session) -> None:
    waiver = session.get(FormTemplate, "form_general_waiver_v1")
    if waiver is None:
        waiver = FormTemplate(
            id="form_general_waiver_v1",
            organization_id=ORGANIZATION_ID,
            name="Patient Health History & Informed Consent",
            kind=FormKind.LIABILITY_WAIVER,
            version=1,
            body=(
                "Clinic intake acknowledgement, informed consent to chiropractic/PT care, "
                "and HIPAA notice."
            ),
            questions=(
                '[{"key":"accepted","label":"I consent to evaluation and treatment",'
                '"type":"boolean"}]'
            ),
            requires_signature=True,
            required_before_booking=True,
            valid_for_days=365,
        )
        session.add(waiver)

    clinical_screen = session.get(FormTemplate, "form_chiro_screening_v1")
    if clinical_screen is None:
        clinical_screen = FormTemplate(
            id="form_chiro_screening_v1",
            organization_id=ORGANIZATION_ID,
            location_id=DEMO_LOCATION_ID,
            modality_id="mod_chiropractic",
            name="Spinal & Contraindication Screening",
            kind=FormKind.SAFETY_SCREENING,
            version=1,
            body="Pre-visit screening for recent fractures, surgeries, or red-flag symptoms.",
            questions=(
                '[{"key":"ready","label":"I reviewed and answered the clinical screening '
                'questions","type":"boolean"}]'
            ),
            requires_signature=False,
            required_before_booking=True,
            valid_for_days=90,
        )
        session.add(clinical_screen)
    session.flush()

    expires_at = datetime.now(timezone.utc) + timedelta(days=90)
    submissions = (
        ClientFormSubmission(
            id="submission_maya_waiver",
            organization_id=ORGANIZATION_ID,
            client_id="client_maya",
            template_id=waiver.id,
            template_version=waiver.version,
            status=FormSubmissionStatus.COMPLETE,
            responses='{"accepted":true}',
            signed_name="Maya Brooks",
            signed_at=datetime.now(timezone.utc),
            expires_at=expires_at,
        ),
        ClientFormSubmission(
            id="submission_maya_chiro",
            organization_id=ORGANIZATION_ID,
            client_id="client_maya",
            template_id=clinical_screen.id,
            template_version=clinical_screen.version,
            status=FormSubmissionStatus.APPROVED,
            responses='{"ready":true}',
            expires_at=expires_at,
            reviewed_by_user_id="dev-owner",
            reviewed_at=datetime.now(timezone.utc),
        ),
        ClientFormSubmission(
            id="submission_jordan_waiver",
            organization_id=ORGANIZATION_ID,
            client_id="client_jordan",
            template_id=waiver.id,
            template_version=waiver.version,
            status=FormSubmissionStatus.COMPLETE,
            responses='{"accepted":true}',
            signed_name="Jordan Lee",
            signed_at=datetime.now(timezone.utc),
            expires_at=expires_at,
        ),
    )
    for submission in submissions:
        if session.get(ClientFormSubmission, submission.id) is None:
            session.add(submission)

    if session.get(ClientSafetyFlag, "flag_jordan_lumbar_precaution") is None:
        session.add(
            ClientSafetyFlag(
                id="flag_jordan_lumbar_precaution",
                organization_id=ORGANIZATION_ID,
                client_id="client_jordan",
                modality_id="mod_decompression",
                severity=SafetyFlagSeverity.WARNING,
                reason="Review prior L4-L5 disc herniation imaging before lumbar decompression.",
                created_by_user_id="dev-owner",
            )
        )


def seed_commerce_records(session: Session) -> None:
    membership_plan = session.get(MembershipPlan, "plan_wellness_care_monthly")
    if membership_plan is None:
        membership_plan = MembershipPlan(
            id="plan_wellness_care_monthly",
            organization_id=ORGANIZATION_ID,
            name="Monthly Wellness Care Plan",
            description="Four chiropractic or physical therapy visits each month.",
            price_cents=19900,
            billing_interval=BillingInterval.MONTHLY,
            included_credits=4,
        )
        session.add(membership_plan)

    package_offer = session.get(PackageOffer, "package_pt_four")
    if package_offer is None:
        package_offer = PackageOffer(
            id="package_pt_four",
            organization_id=ORGANIZATION_ID,
            modality_id="mod_physical_therapy",
            name="PT Rehab 4-Visit Pack",
            description="Four 45-minute physical therapy sessions valid for six months.",
            price_cents=38000,
            included_credits=4,
            valid_for_days=180,
        )
        session.add(package_offer)
    session.flush()

    membership = session.get(ClientMembership, "membership_maya_care_plan")
    if membership is None:
        membership = ClientMembership(
            id="membership_maya_care_plan",
            organization_id=ORGANIZATION_ID,
            client_id="client_maya",
            plan_id=membership_plan.id,
            status=ClientMembershipStatus.ACTIVE,
            starts_on=datetime.now(timezone.utc).date(),
            renews_on=(datetime.now(timezone.utc) + timedelta(days=30)).date(),
            status_reason="Demo care plan",
        )
        session.add(membership)
        session.flush()

    client_package = session.get(ClientPackage, "client_package_jordan_pt")
    if client_package is None:
        client_package = ClientPackage(
            id="client_package_jordan_pt",
            organization_id=ORGANIZATION_ID,
            client_id="client_jordan",
            package_offer_id=package_offer.id,
            credits_granted=package_offer.included_credits,
            expires_at=datetime.now(timezone.utc) + timedelta(days=package_offer.valid_for_days),
            note="Demo care pack purchase",
        )
        session.add(client_package)
        session.flush()

    entries = (
        CreditLedgerEntry(
            id="credit_maya_membership_initial",
            organization_id=ORGANIZATION_ID,
            client_id="client_maya",
            membership_id=membership.id,
            entry_type=CreditEntryType.MEMBERSHIP_GRANT,
            amount=membership_plan.included_credits,
            reason="Initial Monthly Wellness Care Plan credit grant",
            reference_key="membership:membership_maya_care_plan:initial",
            actor_user_id="dev-owner",
        ),
        CreditLedgerEntry(
            id="credit_jordan_package_grant",
            organization_id=ORGANIZATION_ID,
            client_id="client_jordan",
            modality_id=package_offer.modality_id,
            client_package_id=client_package.id,
            entry_type=CreditEntryType.PACKAGE_GRANT,
            amount=package_offer.included_credits,
            reason="PT Rehab 4-Visit Pack issued",
            reference_key="package:client_package_jordan_pt:grant",
            actor_user_id="dev-owner",
        ),
    )
    for entry in entries:
        if session.get(CreditLedgerEntry, entry.id) is None:
            session.add(entry)


def seed_financial_records(session: Session) -> None:
    invoice = session.get(Invoice, "invoice_jordan_stripe_pending")
    if invoice is not None:
        return
    invoice = Invoice(
        id="invoice_jordan_stripe_pending",
        organization_id=ORGANIZATION_ID,
        number="INV-DEMO1001",
        client_id="client_jordan",
        location_id=DEMO_LOCATION_ID,
        status=InvoiceStatus.OPEN,
        currency="usd",
        subtotal_cents=38000,
        tax_cents=0,
        total_cents=38000,
        amount_paid_cents=0,
        amount_refunded_cents=0,
        idempotency_key="invoice:demo-jordan-stripe-pending",
        note="Demo checkout awaiting card confirmation",
        created_by_user_id="dev-owner",
    )
    line = InvoiceLine(
        id="invoice_line_jordan_stripe_pending",
        organization_id=ORGANIZATION_ID,
        invoice_id=invoice.id,
        item_type=InvoiceItemType.PACKAGE,
        package_offer_id="package_pt_four",
        description="PT Rehab 4-Visit Pack",
        modality_id="mod_physical_therapy",
        included_credits=4,
        valid_for_days=180,
        quantity=1,
        unit_amount_cents=38000,
        line_total_cents=38000,
    )
    payment = Payment(
        id="payment_jordan_stripe_pending",
        organization_id=ORGANIZATION_ID,
        invoice_id=invoice.id,
        provider=PaymentProvider.STRIPE,
        status=PaymentStatus.PENDING,
        amount_cents=38000,
        provider_payment_id="pi_demo_pending",
        idempotency_key="payment:demo-jordan-stripe-pending",
        actor_user_id="dev-owner",
    )
    session.add_all([invoice, line])
    session.flush()
    session.add(payment)
    session.flush()
    session.add_all(
        [
            FinancialEvent(
                id="financial_event_demo_invoice_created",
                organization_id=ORGANIZATION_ID,
                invoice_id=invoice.id,
                subject=FinancialEventSubject.INVOICE,
                event_type="invoice.created",
                idempotency_key="invoice:demo-jordan-stripe-pending:created",
                detail='{"total_cents":38000,"currency":"usd"}',
                actor_user_id="dev-owner",
            ),
            FinancialEvent(
                id="financial_event_demo_payment_created",
                organization_id=ORGANIZATION_ID,
                invoice_id=invoice.id,
                payment_id=payment.id,
                subject=FinancialEventSubject.PAYMENT,
                event_type="payment.created",
                idempotency_key="payment:demo-jordan-stripe-pending:created",
                detail='{"provider":"stripe","amount_cents":38000}',
                actor_user_id="dev-owner",
            ),
        ]
    )


DEMO_LEADS = [
    ("Ava", "Martin", "33609", "Tampa", "website", "New Patient Exam", "new", 2),
    ("Ben", "Ortiz", "33609", "Tampa", "referral", "Lower back pain", "contacted", 5),
    ("Chloe", "Reed", "33606", "Tampa", "referral", "Physical Therapy", "trial_booked", 9),
    ("Dev", "Patel", "33629", "Tampa", "website", "Sciatica / Decompression", "contacted", 12),
    ("Ella", "Nguyen", "33602", "Tampa", "social", "Sports Chiropractic", "new", 15),
    ("Finn", "Walsh", "33611", "Tampa", "walk_in", "Neck pain", "lost", 21),
    ("Gia", "Romano", "33609", "Tampa", "event", "Care Plan", "new", 28),
    ("Hugo", "Silva", "33701", "St. Petersburg", "website", "PT Rehab", "contacted", 35),
]


def seed_lead_records(session: Session) -> None:
    for client_id, postal_code, city in (
        ("client_maya", "33609", "Tampa"),
        ("client_jordan", "33629", "Tampa"),
    ):
        client = session.get(Client, client_id)
        if client is not None and not client.postal_code:
            client.postal_code, client.city = postal_code, city
    if session.get(Lead, "lead_demo_1") is not None:
        return
    now = datetime.now(timezone.utc)
    for index, (first, last, postal_code, city, source, interest, stage, days_ago) in enumerate(
        DEMO_LEADS, start=1
    ):
        session.add(
            Lead(
                id=f"lead_demo_{index}",
                organization_id=ORGANIZATION_ID,
                first_name=first,
                last_name=last,
                email=f"{first.lower()}.{last.lower()}@example.invalid",
                postal_code=postal_code,
                city=city,
                source=source,
                interest=interest,
                location_id=DEMO_LOCATION_ID,
                stage=stage,
                created_at=now - timedelta(days=days_ago),
            )
        )


def seed() -> None:
    session = SessionLocal()
    try:
        organization = session.get(Organization, ORGANIZATION_ID)
        if organization is None:
            organization = Organization(
                id=ORGANIZATION_ID,
                name="Unwind Chiropractic & Wellness",
                slug="unwind-chiropractic",
                clerk_organization_id=ORGANIZATION_ID,
                descriptor=(
                    "Chiropractic care, physical therapy, spinal decompression, "
                    "and therapeutic massage"
                ),
            )
            session.add(organization)
            session.commit()

        bind_session_to_organization(session, ORGANIZATION_ID)
        existing_location = session.get(Location, DEMO_LOCATION_ID)
        if existing_location is not None:
            existing_days = set(
                session.execute(
                    select(LocationHours.day_of_week).where(
                        LocationHours.location_id == existing_location.id
                    )
                ).scalars()
            )
            for day_of_week in range(7):
                if day_of_week not in existing_days:
                    session.add(
                        LocationHours(
                            id=f"hours_unwind_{day_of_week}",
                            organization_id=ORGANIZATION_ID,
                            location_id=existing_location.id,
                            day_of_week=day_of_week,
                            opens_at=time(8),
                            closes_at=time(18),
                        )
                    )
            seed_safety_records(session)
            seed_commerce_records(session)
            seed_financial_records(session)
            seed_resource_operation_tasks(session)
            seed_communication_records(session)
            seed_lead_records(session)
            session.commit()
            print("Demo workspace already seeded")
            return

        location = Location(
            id=DEMO_LOCATION_ID,
            organization_id=ORGANIZATION_ID,
            name="Tampa Clinic",
            slug="tampa-clinic",
            city="Tampa",
            region="FL",
            postal_code="33609",
            phone="813-555-0142",
        )
        location_hours = [
            LocationHours(
                id=f"hours_unwind_{day_of_week}",
                organization_id=ORGANIZATION_ID,
                location_id=location.id,
                day_of_week=day_of_week,
                opens_at=time(8),
                closes_at=time(18),
            )
            for day_of_week in range(7)
        ]
        modalities = [
            Modality(
                id="mod_chiropractic",
                organization_id=ORGANIZATION_ID,
                key="chiropractic",
                name="Chiropractic",
                accent_color="#0D9488",
            ),
            Modality(
                id="mod_physical_therapy",
                organization_id=ORGANIZATION_ID,
                key="physical-therapy",
                name="Physical Therapy",
                accent_color="#2F80ED",
            ),
            Modality(
                id="mod_decompression",
                organization_id=ORGANIZATION_ID,
                key="decompression",
                name="Spinal Decompression",
                accent_color="#9B51E0",
            ),
            Modality(
                id="mod_massage",
                organization_id=ORGANIZATION_ID,
                key="massage",
                name="Therapeutic Massage",
                accent_color="#10B981",
            ),
        ]
        services = [
            Service(
                id="svc_chiro_adjustment",
                organization_id=ORGANIZATION_ID,
                location_id=location.id,
                modality_id="mod_chiropractic",
                name="Chiropractic Adjustment",
                description="Targeted spinal manipulation and mobility adjustment",
                duration_minutes=20,
                setup_buffer_minutes=5,
                turnaround_buffer_minutes=5,
                price_cents=6500,
                requires_staff=True,
            ),
            Service(
                id="svc_pt_session",
                organization_id=ORGANIZATION_ID,
                location_id=location.id,
                modality_id="mod_physical_therapy",
                name="Physical Therapy Session",
                description="45-minute therapeutic exercise and manual rehab visit",
                duration_minutes=45,
                setup_buffer_minutes=5,
                turnaround_buffer_minutes=10,
                price_cents=11000,
                requires_staff=True,
            ),
            Service(
                id="svc_decompression_30",
                organization_id=ORGANIZATION_ID,
                location_id=location.id,
                modality_id="mod_decompression",
                name="Spinal Decompression",
                description="Non-surgical lumbar or cervical decompression therapy",
                duration_minutes=30,
                setup_buffer_minutes=5,
                turnaround_buffer_minutes=10,
                price_cents=8500,
                requires_staff=True,
            ),
            Service(
                id="svc_therapeutic_massage",
                organization_id=ORGANIZATION_ID,
                location_id=location.id,
                modality_id="mod_massage",
                name="Therapeutic Massage",
                description="60-minute clinical soft-tissue and trigger-point therapy",
                duration_minutes=60,
                setup_buffer_minutes=5,
                turnaround_buffer_minutes=15,
                price_cents=9500,
                requires_staff=True,
            ),
        ]
        resources = [
            Resource(
                id="res_adj_one",
                organization_id=ORGANIZATION_ID,
                location_id=location.id,
                modality_id="mod_chiropractic",
                name="Adjustment Room 1",
                kind=ResourceKind.ROOM,
                status=ResourceStatus.AVAILABLE,
            ),
            Resource(
                id="res_pt_bay_one",
                organization_id=ORGANIZATION_ID,
                location_id=location.id,
                modality_id="mod_physical_therapy",
                name="PT Rehab Bay 1",
                kind=ResourceKind.STATION,
                status=ResourceStatus.AVAILABLE,
                capacity=2,
            ),
            Resource(
                id="res_decomp_one",
                organization_id=ORGANIZATION_ID,
                location_id=location.id,
                modality_id="mod_decompression",
                name="Decompression Suite",
                kind=ResourceKind.EQUIPMENT,
                status=ResourceStatus.MAINTENANCE,
            ),
            Resource(
                id="res_massage_one",
                organization_id=ORGANIZATION_ID,
                location_id=location.id,
                modality_id="mod_massage",
                name="Massage Room 1",
                kind=ResourceKind.ROOM,
                status=ResourceStatus.AVAILABLE,
            ),
        ]
        clients = [
            Client(
                id="client_maya",
                organization_id=ORGANIZATION_ID,
                first_name="Maya",
                last_name="Brooks",
                email="maya.brooks@example.invalid",
                phone="813-555-0188",
                home_location_id=location.id,
            ),
            Client(
                id="client_jordan",
                organization_id=ORGANIZATION_ID,
                first_name="Jordan",
                last_name="Lee",
                email="jordan.lee@example.invalid",
                phone="813-555-0194",
                home_location_id=location.id,
            ),
        ]
        session.add(location)
        session.add_all(location_hours + modalities + services + resources + clients)
        session.add_all(
            ServiceResource(
                id=f"service_resource_demo_{index}",
                organization_id=ORGANIZATION_ID,
                service_id=service.id,
                resource_id=resource.id,
            )
            for index, (service, resource) in enumerate(
                zip(services, resources, strict=True), start=1
            )
        )
        session.flush()
        seed_safety_records(session)
        seed_commerce_records(session)
        seed_financial_records(session)
        seed_resource_operation_tasks(session)
        seed_communication_records(session)

        starts = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) + timedelta(
            hours=2
        )
        for index, (client, service, resource) in enumerate(
            zip(clients * 2, services, resources, strict=True)
        ):
            starts_at = starts + timedelta(hours=index * 2)
            ends_at = starts_at + timedelta(minutes=service.duration_minutes)
            appointment = Appointment(
                id=f"appt_demo_{index + 1}",
                organization_id=ORGANIZATION_ID,
                location_id=location.id,
                client_id=client.id,
                service_id=service.id,
                starts_at=starts_at,
                ends_at=ends_at,
                status=AppointmentStatus.CONFIRMED,
                source="demo",
            )
            session.add(appointment)
            session.add(
                AppointmentResource(
                    id=f"appt_resource_demo_{index + 1}",
                    organization_id=ORGANIZATION_ID,
                    appointment_id=appointment.id,
                    resource_id=resource.id,
                    reserved_from=starts_at - timedelta(minutes=service.setup_buffer_minutes),
                    reserved_to=ends_at + timedelta(minutes=service.turnaround_buffer_minutes),
                )
            )
        session.flush()
        seed_lead_records(session)
        session.commit()
        print("Seeded Unwind Chiropractic & Wellness demo workspace")
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


if __name__ == "__main__":
    seed()
