"""Clinical workflow services: consultation lifecycle, finalization, and visit completion."""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from clinic.services import log_event

from .models import (
    ClinicalExamination,
    EyeglassPrescription,
    EyeFinding,
    EyeMeasurement,
    FollowUpRecommendation,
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
    prescription = getattr(examination, "eyeglass_prescription", None)
    finalized_at = timezone.now()
    if prescription:
        prescription.full_clean()
        if prescription.status == EyeglassPrescription.Status.DRAFT:
            prescription.status = EyeglassPrescription.Status.ACTIVE
            prescription.finalized_at = finalized_at
            prescription.save(update_fields=["status", "finalized_at", "updated_at"])
            log_event(
                actor=user,
                action="prescription.finalized",
                resource=prescription,
                metadata={"visit_number": examination.visit.visit_number},
            )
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
    examination._allow_finalized_amendment = True
    examination.status = ClinicalExamination.Status.IN_PROGRESS
    examination.finalized_at = None
    examination.finalized_by = None
    examination.updated_by = user
    examination.save()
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
