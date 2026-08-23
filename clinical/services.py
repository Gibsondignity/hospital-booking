"""Clinical workflow services: consultation lifecycle, finalization, and visit completion."""

from datetime import date, timedelta

from django.conf import settings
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
    visual_acuity, _ = VisualAcuity.objects.get_or_create(examination=exam)
    measurements, _ = EyeMeasurement.objects.get_or_create(examination=exam)
    EyeFinding.objects.get_or_create(examination=exam, eye=EyeFinding.Eye.OD)
    EyeFinding.objects.get_or_create(examination=exam, eye=EyeFinding.Eye.OS)
    FollowUpRecommendation.objects.get_or_create(examination=exam, patient=exam.patient)
    Refraction.objects.get_or_create(examination=exam, stage=Refraction.Stage.OBJECTIVE)
    Refraction.objects.get_or_create(examination=exam, stage=Refraction.Stage.SUBJECTIVE)
    return {
        "visual_acuity": visual_acuity,
        "measurements": measurements,
    }


def start_consultation(visit, user):
    if visit.status not in {visit.Status.WAITING, visit.Status.IN_CONSULTATION}:
        raise ValidationError("This visit is not available for consultation.")
    if not user.is_clinician:
        raise ValidationError("Only clinicians can start consultations.")
    exam, created = get_or_create_examination(visit, user)
    if visit.status == visit.Status.WAITING:
        visit.status = visit.Status.IN_CONSULTATION
        visit.consultation_started_at = timezone.now()
        visit.save(update_fields=["status", "consultation_started_at", "updated_at"])
    log_event(
        actor=user,
        action="consultation.started",
        resource=exam,
        metadata={"visit_number": visit.visit_number, "patient_number": visit.patient.patient_number},
    )
    return exam


def save_draft(examination, user):
    if examination.status == ClinicalExamination.Status.FINALIZED:
        raise ValidationError("Finalized examinations cannot be modified.")
    examination.status = ClinicalExamination.Status.DRAFT
    examination.updated_by = user
    examination.save(update_fields=["status", "updated_by", "updated_at"])
    log_event(
        actor=user,
        action="examination.draft_saved",
        resource=examination,
        metadata={"visit_number": examination.visit.visit_number},
    )


def finalize_examination(examination, user):
    if examination.status == ClinicalExamination.Status.FINALIZED:
        raise ValidationError("This examination has already been finalized.")
    if not user.has_perm("clinical.finalize_examination"):
        raise ValidationError("You do not have permission to finalize examinations.")
    if not examination.chief_complaint:
        raise ValidationError("Chief complaint is required before finalization.")
    with transaction.atomic():
        examination.status = ClinicalExamination.Status.FINALIZED
        examination.finalized_at = timezone.now()
        examination.updated_by = user
        examination.save(update_fields=["status", "finalized_at", "updated_by", "updated_at"])
        prescription = getattr(examination, "eyeglass_prescription", None)
        if prescription and prescription.status == EyeglassPrescription.Status.DRAFT:
            prescription.status = EyeglassPrescription.Status.ACTIVE
            prescription.finalized_at = timezone.now()
            prescription.save(update_fields=["status", "finalized_at", "updated_at"])
            log_event(
                actor=user,
                action="prescription.finalized",
                resource=prescription,
                metadata={"visit_number": examination.visit.visit_number},
            )
        log_event(
            actor=user,
            action="examination.finalized",
            resource=examination,
            metadata={"visit_number": examination.visit.visit_number},
        )


def complete_visit(visit, user):
    if visit.status != visit.Status.IN_CONSULTATION:
        raise ValidationError("Only visits currently in consultation can be completed.")
    if not user.has_perm("visits.change_visit"):
        raise ValidationError("You do not have permission to complete visits.")
    with transaction.atomic():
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


def amend_finalized_examination(examination, user, reason=None):
    if examination.status != ClinicalExamination.Status.FINALIZED:
        raise ValidationError("Only finalized examinations can be amended.")
    if not user.has_perm("clinical.amend_finalized_examination"):
        raise ValidationError("You do not have permission to amend finalized examinations.")
    examination._allow_finalized_amendment = True
    examination.status = ClinicalExamination.Status.IN_PROGRESS
    examination.finalized_at = None
    examination.updated_by = user
    examination.save()
    log_event(
        actor=user,
        action="examination.amended",
        resource=examination,
        metadata={"visit_number": examination.visit.visit_number, "reason": reason or ""},
    )


def get_previous_prescription(patient, current_examination):
    return (
        EyeglassPrescription.objects.filter(
            patient=patient,
            status=EyeglassPrescription.Status.ACTIVE,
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
