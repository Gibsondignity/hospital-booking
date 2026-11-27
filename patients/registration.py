"""Shared, atomic patient registration used by reception intake paths."""

from uuid import UUID, uuid4

from django.db import IntegrityError, transaction

from clinic.services import log_event
from clinic.sms import enqueue_patient_welcome

from .models import Patient


def patient_for_registration_key(value):
    try:
        key = UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None
    return Patient.objects.filter(registration_key=key).first()


def register_patient(*, form, actor):
    """Save a new patient, audit event and unique welcome outbox row together.

    Returns ``(patient, created)``. Replayed form keys resolve to the original
    patient without creating another audit event or welcome message.
    """
    key = form.cleaned_data.get("registration_key") or uuid4()
    try:
        with transaction.atomic():
            existing = Patient.objects.filter(registration_key=key).first()
            if existing:
                return existing, False

            patient = form.save(commit=False)
            patient.registration_key = key
            patient.registered_by = actor
            patient.save()
            log_event(actor=actor, action="patient.created", resource=patient)
            enqueue_patient_welcome(patient)
            return patient, True
    except IntegrityError:
        # Concurrent replay of the same form key: the unique constraint picks
        # one registration, while the losing transaction rolls back cleanly.
        existing = Patient.objects.filter(registration_key=key).first()
        if existing:
            return existing, False
        raise
