"""Clinical workflow services: consultation lifecycle, finalization, and visit completion."""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from clinic.models import ClinicConfiguration
from clinic.services import log_event

from .models import (
    ClinicalAmendment,
    ClinicalExamination,
    EyeglassPrescription,
    EyeglassPrescriptionIssue,
    EyeFinding,
    EyeMeasurement,
    FollowUpRecommendation,
    PatientExaminationSummary,
    Refraction,
    VisualAcuity,
)


def get_or_create_examination(visit, user):
    exam, created = ClinicalExamination.objects.get_or_create(
        visit=visit,
        defaults={
            "patient": visit.patient,
            "practitioner": user,
            "created_by": user,
        },
    )
    if not created and not exam.practitioner_id:
        exam.practitioner = user
        exam.save(update_fields=["practitioner", "updated_at"])
    return exam, created


def get_or_create_related(exam):
    if exam.status == ClinicalExamination.Status.FINALIZED:
        raise ValidationError("Finalized examinations cannot be expanded with new editable records.")
    visual_acuity, _ = VisualAcuity.objects.get_or_create(examination=exam)
    measurements, _ = EyeMeasurement.objects.get_or_create(examination=exam)
    EyeFinding.objects.get_or_create(examination=exam, eye=EyeFinding.Eye.OD)
    EyeFinding.objects.get_or_create(examination=exam, eye=EyeFinding.Eye.OS)
    Refraction.objects.get_or_create(examination=exam, stage=Refraction.Stage.OBJECTIVE)
    Refraction.objects.get_or_create(examination=exam, stage=Refraction.Stage.SUBJECTIVE)
    return {
        "visual_acuity": visual_acuity,
        "measurements": measurements,
    }


def _can_manage_examination(user, examination):
    return user.is_clinic_administrator or examination.practitioner_id == user.pk


@transaction.atomic
def start_consultation(visit, user):
    from appointment.models import Appointment
    from visits.models import Visit

    visit = Visit.objects.select_for_update().select_related("patient", "appointment", "practitioner").get(pk=visit.pk)
    if visit.status not in {visit.Status.WAITING, visit.Status.IN_CONSULTATION}:
        raise ValidationError("This visit is not available for consultation.")
    if not user.is_clinician:
        raise ValidationError("Only clinicians can start consultations.")
    if visit.practitioner_id and visit.practitioner_id != user.pk:
        raise ValidationError("This visit is assigned to another practitioner.")
    practitioner_assigned = not visit.practitioner_id
    if not visit.practitioner_id:
        visit.practitioner = user
    exam, created = get_or_create_examination(visit, user)
    if not _can_manage_examination(user, exam):
        raise ValidationError("This examination belongs to another practitioner.")
    if visit.status == visit.Status.WAITING:
        visit.status = visit.Status.IN_CONSULTATION
        visit.consultation_started_at = timezone.now()
        visit.save(update_fields=["practitioner", "status", "consultation_started_at", "updated_at"])
        if visit.appointment_id:
            visit.appointment.status = Appointment.Status.IN_CONSULTATION
            visit.appointment.save(update_fields=["status", "updated_at"])
        log_event(
            actor=user,
            action="consultation.started",
            resource=exam,
            metadata={"visit_number": visit.visit_number, "patient_number": visit.patient.patient_number},
        )
    elif not created:
        if practitioner_assigned:
            visit.save(update_fields=["practitioner", "updated_at"])
        log_event(
            actor=user,
            action="consultation.continued",
            resource=exam,
            metadata={"visit_number": visit.visit_number},
        )
    get_or_create_related(exam)
    return exam


@transaction.atomic
def prepare_preconsultation(visit, user):
    """Create/retrieve limited nurse observations without starting consultation."""
    from visits.models import Visit

    if not user.has_perm("clinical.record_preconsult_observations"):
        raise ValidationError("You do not have permission to record pre-consultation observations.")
    visit = Visit.objects.select_for_update().select_related("patient", "practitioner").get(pk=visit.pk)
    if visit.status not in {Visit.Status.WAITING, Visit.Status.IN_CONSULTATION}:
        raise ValidationError("This visit is not available for pre-consultation observations.")
    if not visit.practitioner or not visit.practitioner.is_clinician:
        raise ValidationError("Assign an optometrist or ophthalmologist before recording observations.")
    exam, _ = ClinicalExamination.objects.get_or_create(
        visit=visit,
        defaults={
            "patient": visit.patient,
            "practitioner": visit.practitioner,
            "created_by": user,
        },
    )
    if exam.patient_id != visit.patient_id:
        raise ValidationError("The examination patient does not match the visit patient.")
    get_or_create_related(exam)
    return exam


def save_draft(examination, user):
    if examination.status == ClinicalExamination.Status.FINALIZED:
        raise ValidationError("Finalized examinations cannot be modified.")
    if not _can_manage_examination(user, examination):
        raise ValidationError("This examination belongs to another practitioner.")
    examination.status = ClinicalExamination.Status.DRAFT
    examination.updated_by = user
    examination.save(update_fields=["status", "updated_by", "updated_at"])
    log_event(
        actor=user,
        action="examination.draft_saved",
        resource=examination,
        metadata={"visit_number": examination.visit.visit_number},
    )


@transaction.atomic
def finalize_examination(examination, user):
    if not user.has_perm("clinical.finalize_examination"):
        raise ValidationError("You do not have permission to finalize examinations.")
    examination = (
        ClinicalExamination.objects.select_for_update()
        .select_related("visit", "patient", "practitioner")
        .get(pk=examination.pk)
    )
    if examination.status == ClinicalExamination.Status.FINALIZED:
        raise ValidationError("This examination has already been finalized.")
    if not _can_manage_examination(user, examination):
        raise ValidationError("Only the assigned practitioner can finalize this examination.")
    if examination.visit.patient_id != examination.patient_id:
        raise ValidationError("The examination patient does not match the visit patient.")
    if examination.visit.status != examination.visit.Status.IN_CONSULTATION:
        raise ValidationError("The visit must be in consultation before finalization.")
    if not examination.chief_complaint:
        raise ValidationError("Chief complaint is required before finalization.")
    diagnoses = examination.diagnoses.select_related("diagnosis")
    if diagnoses.filter(is_primary=True).count() != 1:
        raise ValidationError("Exactly one primary diagnosis is required before finalization.")
    for diagnosis in diagnoses:
        diagnosis.full_clean()
    follow_up = getattr(examination, "follow_up", None)
    if follow_up:
        follow_up.full_clean()
    finalized_at = timezone.now()
    examination.status = ClinicalExamination.Status.FINALIZED
    examination.finalized_at = finalized_at
    examination.finalized_by = user
    examination.updated_by = user
    examination.save(update_fields=["status", "finalized_at", "finalized_by", "updated_by", "updated_at"])
    log_event(
        actor=user,
        action="examination.finalized",
        resource=examination,
        metadata={"visit_number": examination.visit.visit_number},
    )


PRESCRIPTION_VALUE_FIELDS = (
    "od_sphere", "od_cylinder", "od_axis", "od_add", "od_prism", "od_base",
    "os_sphere", "os_cylinder", "os_axis", "os_add", "os_prism", "os_base",
    "binocular_pd", "od_monocular_pd", "os_monocular_pd",
)


def _prescription_issue_snapshot(prescription):
    patient = prescription.patient
    prescriber = prescription.prescriber
    profile = getattr(prescriber, "staff_profile", None)
    clinic = ClinicConfiguration.active()
    clinic_data = {}
    if clinic:
        clinic_data = {
            "name": clinic.name, "address": clinic.address, "city": clinic.city,
            "region": clinic.region, "phone": clinic.phone, "email": clinic.email,
            "logo_url": clinic.logo.url if clinic.logo else "",
        }
    return {
        "clinic": clinic_data,
        "patient_name": patient.full_name,
        "patient_number": patient.patient_number,
        "prescription_number": prescription.prescription_number,
        "prescription_type": prescription.get_prescription_type_display(),
        "issue_date": prescription.issue_date.strftime("%d %b %Y"),
        "valid_until": prescription.valid_until.strftime("%d %b %Y") if prescription.valid_until else "",
        "prescriber_name": prescriber.get_full_name() or prescriber.username,
        "professional_title": profile.professional_title if profile else "",
        "registration_number": profile.registration_number if profile else "",
        "values": {
            field: (str(getattr(prescription, field)) if getattr(prescription, field) is not None else None)
            for field in PRESCRIPTION_VALUE_FIELDS
        },
    }


@transaction.atomic
def finalize_prescription(prescription, user):
    """Issue a reviewed draft and freeze a complete print snapshot."""
    if not user.has_perm("clinical.finalize_prescription") or not user.is_clinician:
        raise ValidationError("Only an authorized clinician can finalize a prescription.")
    examination = ClinicalExamination.objects.select_for_update().select_related(
        "patient", "visit", "practitioner"
    ).get(pk=prescription.examination_id)
    if examination.status != ClinicalExamination.Status.FINALIZED:
        raise ValidationError("Finalize the examination before issuing its prescription.")
    if examination.practitioner_id != user.pk:
        raise ValidationError("Only the assigned clinician can issue this prescription.")
    prescription = EyeglassPrescription.objects.select_for_update().select_related(
        "patient", "prescriber", "prescriber__staff_profile", "examination"
    ).get(pk=prescription.pk)
    if prescription.status != EyeglassPrescription.Status.DRAFT:
        raise ValidationError("Only a reviewed draft prescription can be issued.")
    if prescription.prescriber_id != user.pk:
        raise ValidationError("The assigned clinician must be the prescription's prescriber.")
    prescription.full_clean()
    previous_count = prescription.issues.count()
    amendment = None
    if previous_count:
        amendment = ClinicalAmendment.objects.filter(
            examination=examination, prescription_issues__isnull=True
        ).order_by("-amended_at", "-pk").first()
        if amendment is None:
            raise ValidationError("A corrected prescription needs an attributed examination amendment first.")
    prescription.status = EyeglassPrescription.Status.ACTIVE
    prescription.finalized_at = timezone.now()
    prescription._allow_issue_after_finalization = True
    prescription.save(update_fields=["status", "finalized_at", "updated_at"])
    issue = EyeglassPrescriptionIssue.objects.create(
        prescription=prescription,
        amendment=amendment,
        version=previous_count + 1,
        snapshot=_prescription_issue_snapshot(prescription),
        issued_by=user,
    )
    log_event(
        actor=user,
        action="prescription.finalized" if issue.version == 1 else "prescription.amended_and_issued",
        resource=prescription,
        metadata={
            "visit_number": examination.visit.visit_number,
            "version": issue.version,
            "amendment_reason": amendment.reason if amendment else "",
        },
    )
    return issue


@transaction.atomic
def copy_final_refraction_to_prescription(examination, user):
    """Explicitly copy final refraction and PD into the editable Rx draft."""
    if not user.is_clinician or not user.has_perm("clinical.change_eyeglassprescription"):
        raise ValidationError("Only the assigned clinician can copy final refraction values.")
    examination = ClinicalExamination.objects.select_for_update().select_related(
        "patient", "visit", "practitioner"
    ).get(pk=examination.pk)
    if examination.status == ClinicalExamination.Status.FINALIZED:
        raise ValidationError("This examination is finalized. Amend it before changing the prescription.")
    if examination.practitioner_id != user.pk:
        raise ValidationError("Only the assigned clinician can copy this refraction.")
    refraction = examination.refractions.filter(stage=Refraction.Stage.SUBJECTIVE).first()
    if not refraction:
        raise ValidationError("Save the final refraction before copying it to a prescription.")
    optical_fields = (
        "od_sphere", "od_cylinder", "od_add", "od_prism",
        "os_sphere", "os_cylinder", "os_add", "os_prism",
    )
    if not any(getattr(refraction, field) is not None for field in optical_fields):
        raise ValidationError("The saved final refraction has no optical values to copy.")
    prescription = getattr(examination, "eyeglass_prescription", None)
    if prescription and prescription.status != EyeglassPrescription.Status.DRAFT:
        raise ValidationError("Only a draft prescription can be updated from refraction.")
    if not prescription:
        prescription = EyeglassPrescription(
            examination=examination, patient=examination.patient, visit=examination.visit,
            prescriber=user, issue_date=timezone.localdate(),
        )
    for field in PRESCRIPTION_VALUE_FIELDS:
        if hasattr(refraction, field):
            setattr(prescription, field, getattr(refraction, field))
    measurements = getattr(examination, "measurements", None)
    if measurements:
        prescription.binocular_pd = measurements.binocular_pd
        prescription.od_monocular_pd = measurements.od_monocular_pd
        prescription.os_monocular_pd = measurements.os_monocular_pd
    prescription.full_clean()
    prescription.save()
    examination.status = ClinicalExamination.Status.IN_PROGRESS
    examination.updated_by = user
    examination.save(update_fields=["status", "updated_by", "updated_at"])
    log_event(
        actor=user, action="prescription.copied_from_final_refraction", resource=prescription,
        metadata={"visit_number": examination.visit.visit_number},
    )
    return prescription


def _summary_value(value, unit=""):
    return None if value in (None, "") else f"{value}{unit}"


def _summary_row(label, right, left, unit=""):
    right, left = _summary_value(right, unit), _summary_value(left, unit)
    return {"label": label, "right": right, "left": left} if right or left else None


@transaction.atomic
def release_patient_summary(
    examination, user, *, include_visual_acuity=False, include_final_refraction=False,
    include_measurements=False, include_eye_findings=False, include_diagnoses=False, patient_message="",
):
    """Freeze only the results explicitly selected for patient release."""
    if not user.has_perm("clinical.release_patient_summary") or not user.is_clinician:
        raise ValidationError("Only an authorized clinician can approve patient-facing results.")
    examination = ClinicalExamination.objects.select_for_update().select_related("patient", "practitioner").get(pk=examination.pk)
    if examination.status != ClinicalExamination.Status.FINALIZED:
        raise ValidationError("Finalize the examination before releasing a patient summary.")
    if examination.practitioner_id != user.pk:
        raise ValidationError("Only the assigned clinician can release this summary.")
    sections = []
    if include_visual_acuity:
        va = getattr(examination, "visual_acuity", None)
        if va:
            rows = []
            for label, right, left in (
                ("Distance, unaided", "od_distance_unaided", "os_distance_unaided"),
                ("Distance, aided", "od_distance_aided", "os_distance_aided"),
                ("Pinhole", "od_distance_pinhole", "os_distance_pinhole"),
                ("Near, unaided", "od_near_unaided", "os_near_unaided"),
                ("Near, aided", "od_near_aided", "os_near_aided"),
            ):
                row = _summary_row(label, getattr(va, right), getattr(va, left))
                if row:
                    rows.append(row)
            if rows:
                sections.append({"title": "Visual acuity", "rows": rows})
    if include_final_refraction:
        refraction = examination.refractions.filter(stage=Refraction.Stage.SUBJECTIVE).first()
        if refraction:
            rows = []
            for label, right, left, unit in (
                ("Sphere", "od_sphere", "os_sphere", " D"),
                ("Cylinder", "od_cylinder", "os_cylinder", " D"),
                ("Axis", "od_axis", "os_axis", "°"),
                ("Addition", "od_add", "os_add", " D"),
                ("Prism", "od_prism", "os_prism", " Δ"),
                ("Best corrected acuity", "od_visual_acuity", "os_visual_acuity", ""),
            ):
                row = _summary_row(label, getattr(refraction, right), getattr(refraction, left), unit)
                if row:
                    rows.append(row)
            if rows:
                sections.append({"title": "Final refraction", "rows": rows})
    if include_measurements:
        measurements = getattr(examination, "measurements", None)
        if measurements:
            rows = []
            for label, right, left, unit in (
                ("Intraocular pressure", "od_iop", "os_iop", " mmHg"),
                ("K1", "od_k1", "os_k1", " D"),
                ("K2", "od_k2", "os_k2", " D"),
                ("Monocular pupillary distance", "od_monocular_pd", "os_monocular_pd", " mm"),
            ):
                row = _summary_row(label, getattr(measurements, right), getattr(measurements, left), unit)
                if row:
                    rows.append(row)
            if measurements.binocular_pd is not None:
                rows.append({"label": "Binocular pupillary distance", "right": f"{measurements.binocular_pd} mm", "left": None})
            if rows:
                sections.append({"title": "Measurements", "rows": rows})
    if include_eye_findings:
        rows = []
        fields = (
            ("Eyelids", "eyelids"), ("Lashes", "lashes"), ("Conjunctiva", "conjunctiva"),
            ("Cornea", "cornea"), ("Anterior chamber", "anterior_chamber"), ("Iris", "iris"),
            ("Pupil", "pupil"), ("Lens", "lens"), ("Optic disc", "optic_disc"),
            ("Cup-to-disc ratio", "cup_disc_ratio"), ("Macula", "macula"), ("Vessels", "vessels"),
            ("Retina", "retina"), ("Vitreous", "vitreous"),
        )
        for eye, short in ((EyeFinding.Eye.OD, "OD"), (EyeFinding.Eye.OS, "OS")):
            finding = examination.eye_findings.filter(eye=eye).first()
            if not finding:
                continue
            for label, field in fields:
                value = getattr(finding, field)
                if value not in (None, ""):
                    rows.append({"label": f"{label} · {short}", "right": str(value), "left": None})
            for label, field in (("Anterior segment", "anterior_normal"), ("Posterior segment", "posterior_normal")):
                value = getattr(finding, field)
                if value is not None:
                    rows.append({"label": f"{label} · {short}", "right": "Normal" if value else "Abnormal", "left": None})
        if rows:
            sections.append({"title": "Eye examination findings", "rows": rows})
    if include_diagnoses:
        names = list(examination.diagnoses.select_related("diagnosis").order_by("-is_primary", "diagnosis__name").values_list("diagnosis__name", flat=True))
        if names:
            sections.append({"title": "Diagnoses", "items": names})
    version = (examination.patient_summaries.order_by("-version").values_list("version", flat=True).first() or 0) + 1
    summary = PatientExaminationSummary.objects.create(
        examination=examination, version=version, patient_name=examination.patient.full_name,
        patient_number=examination.patient.patient_number, results=sections,
        patient_message=(patient_message or "").strip(), released_by=user,
    )
    log_event(actor=user, action="examination.patient_summary_released", resource=examination,
              metadata={"version": version, "groups": [section["title"] for section in sections]})
    return summary


@transaction.atomic
def complete_visit(visit, user):
    from visits.models import Visit

    if not user.has_perm("visits.change_visit"):
        raise ValidationError("You do not have permission to complete visits.")
    visit = Visit.objects.select_for_update().select_related("appointment", "patient", "practitioner").get(pk=visit.pk)
    if visit.status != visit.Status.IN_CONSULTATION:
        raise ValidationError("Only visits currently in consultation can be completed.")
    examination = getattr(visit, "clinical_examination", None)
    if not examination or examination.status != ClinicalExamination.Status.FINALIZED:
        raise ValidationError("Finalize the clinical examination before completing the visit.")
    if not _can_manage_examination(user, examination):
        raise ValidationError("Only the assigned practitioner can complete this visit.")
    visit.status = visit.Status.COMPLETED
    visit.consultation_ended_at = timezone.now()
    visit.save(update_fields=["status", "consultation_ended_at", "updated_at"])
    if visit.appointment:
        visit.appointment.status = visit.appointment.Status.COMPLETED
        visit.appointment.save(update_fields=["status", "updated_at"])
    log_event(
        actor=user,
        action="visit.completed",
        resource=visit,
        metadata={"visit_number": visit.visit_number},
    )


@transaction.atomic
def amend_finalized_examination(examination, user, reason=None):
    if examination.status != ClinicalExamination.Status.FINALIZED:
        raise ValidationError("Only finalized examinations can be amended.")
    if not user.has_perm("clinical.amend_finalized_examination"):
        raise ValidationError("You do not have permission to amend finalized examinations.")
    if not (reason or "").strip():
        raise ValidationError("An amendment reason is required.")
    ClinicalAmendment.objects.create(
        examination=examination,
        amended_by=user,
        reason=reason.strip(),
    )
    examination._allow_finalized_amendment = True
    examination.status = ClinicalExamination.Status.IN_PROGRESS
    examination.finalized_at = None
    examination.finalized_by = None
    examination.updated_by = user
    examination.save()
    if examination.visit.status == examination.visit.Status.COMPLETED:
        examination.visit.status = examination.visit.Status.IN_CONSULTATION
        examination.visit.consultation_ended_at = None
        examination.visit.save(update_fields=["status", "consultation_ended_at", "updated_at"])
        if examination.visit.appointment_id:
            from appointment.models import Appointment
            appointment = examination.visit.appointment
            appointment.status = Appointment.Status.IN_CONSULTATION
            appointment.save(update_fields=["status", "updated_at"])
    prescription = getattr(examination, "eyeglass_prescription", None)
    if prescription and prescription.status == EyeglassPrescription.Status.ACTIVE:
        prescription._allow_finalized_amendment = True
        prescription.status = EyeglassPrescription.Status.DRAFT
        prescription.finalized_at = None
        prescription.save(update_fields=["status", "finalized_at", "updated_at"])
    log_event(
        actor=user,
        action="examination.amended",
        resource=examination,
        metadata={"visit_number": examination.visit.visit_number, "reason": reason.strip()},
    )


def get_previous_prescription(patient, current_examination):
    return (
        EyeglassPrescription.objects.filter(
            patient=patient,
            status__in=[
                EyeglassPrescription.Status.ACTIVE,
                EyeglassPrescription.Status.EXPIRED,
                EyeglassPrescription.Status.SUPERSEDED,
            ],
        )
        .exclude(examination=current_examination)
        .order_by("-issue_date")
        .first()
    )


def create_follow_up_appointment(follow_up, user):
    if not follow_up.required or not follow_up.due_date:
        raise ValidationError("A required follow-up with a due date is needed to create an appointment.")
    if follow_up.due_date < timezone.localdate():
        raise ValidationError("The follow-up date cannot be in the past.")
    from appointment.models import Appointment
    from visits.models import Visit
    appointment = Appointment.objects.create(
        patient=follow_up.patient,
        appointment_date=follow_up.due_date,
        appointment_time="09:00",
        appointment_type=Appointment.AppointmentType.FOLLOW_UP,
        reason=follow_up.reason,
        notes=f"Auto-created from follow-up recommendation on {timezone.localdate()}.",
        created_by=user,
    )
    log_event(
        actor=user,
        action="appointment.follow_up_created",
        resource=appointment,
        metadata={"follow_up_due": str(follow_up.due_date)},
    )
    return appointment
