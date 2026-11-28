"""Transactional SMS outbox, bounded web workers and signed delivery reports."""

import hashlib
import hmac
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.db import OperationalError, close_old_connections, transaction
from django.db.models import F, Q
from django.contrib.auth.hashers import check_password, make_password
from django.utils import timezone

from patients.models import Patient

from .models import ClinicConfiguration, SMSDeliveryReport, SMSOutboxMessage, SecurityCodeChallenge
from .services import normalise_ghana_phone, send_sms, valid_ghana_phone

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 5
CLAIM_TTL = timedelta(seconds=90)
RETRY_BASE_SECONDS = 30
RETRY_MAX_SECONDS = 300
WEB_WORKERS = 2
WEB_MAX_IN_FLIGHT = 6
CLINIC_BRAND = "Eye Solutions"
CLINIC_PHONE_TEXT = "030 266 4363 or 0550719972"

_executor = None
_executor_lock = threading.Lock()
_in_flight = threading.BoundedSemaphore(WEB_MAX_IN_FLIGHT)


def enqueue_patient_welcome(patient):
    """Create the patient-scoped welcome event inside the registration transaction."""
    recipient = normalise_ghana_phone(patient.phone)
    reason = "The patient's current phone number is not a valid Ghana number." if not valid_ghana_phone(recipient) else ""
    message = (
        f"Welcome to {CLINIC_BRAND}. Your patient number is {patient.patient_number}. "
        f"For appointments, call 030 266 4363 or 0550719972."
    )

    row, created = SMSOutboxMessage.objects.get_or_create(
        event_key=f"patient-welcome:{patient.pk}",
        defaults={
            "patient": patient,
            "event": SMSOutboxMessage.Event.PATIENT_WELCOME,
            "recipient": recipient if valid_ghana_phone(recipient) else "",
            "message": message,
            "status": SMSOutboxMessage.Status.SUPPRESSED if reason else SMSOutboxMessage.Status.QUEUED,
            "suppressed_reason": reason,
        },
    )
    if created and row.status == SMSOutboxMessage.Status.QUEUED:
        transaction.on_commit(lambda message_id=row.pk: submit_sms_work(message_id))
    return row


def derive_security_code(challenge_id):
    """Derive a cryptographically unpredictable code without persisting its plaintext."""
    key = settings.SECRET_KEY.encode("utf-8")
    digest = hmac.new(key, f"eye-solutions-security-code:{challenge_id}".encode("ascii"), hashlib.sha256).digest()
    return f"{int.from_bytes(digest[:8], 'big') % 100_000_000:08d}"


def enqueue_security_code(*, user, purpose, phone):
    """Create a hash-only, five-minute challenge and queue its SMS after commit."""
    from datetime import timedelta

    from .services import normalise_ghana_phone

    normalized_phone = normalise_ghana_phone(phone)
    now = timezone.now()
    with transaction.atomic():
        SecurityCodeChallenge.objects.filter(
            user=user,
            purpose=purpose,
            used_at__isnull=True,
            invalidated_at__isnull=True,
        ).update(invalidated_at=now)
        challenge_id = uuid4()
        code_hash = make_password(derive_security_code(challenge_id))
        challenge = SecurityCodeChallenge.objects.create(
            id=challenge_id,
            user=user,
            purpose=purpose,
            phone=normalized_phone,
            code_hash=code_hash,
            expires_at=now + timedelta(minutes=5),
        )
        row = SMSOutboxMessage.objects.create(
            event_key=f"security-code:{challenge.pk}",
            event=SMSOutboxMessage.Event.SECURITY_CODE,
            security_challenge=challenge,
            recipient=normalized_phone,
            message="",
            status=SMSOutboxMessage.Status.QUEUED,
        )
        transaction.on_commit(lambda message_id=row.pk: submit_sms_work(message_id))
    return challenge


def _queue_message(*, event_key, event, message, recipient, patient=None, appointment_request=None, appointment=None, reason=""):
    recipient = normalise_ghana_phone(recipient)
    if not reason and not valid_ghana_phone(recipient):
        reason = "Recipient is not a valid Ghana phone number."
    row, created = SMSOutboxMessage.objects.get_or_create(
        event_key=event_key,
        defaults={
            "patient": patient,
            "appointment_request": appointment_request,
            "appointment": appointment,
            "event": event,
            "recipient": recipient if valid_ghana_phone(recipient) else "",
            "message": message,
            "status": SMSOutboxMessage.Status.SUPPRESSED if reason else SMSOutboxMessage.Status.QUEUED,
            "suppressed_reason": reason,
        },
    )
    if created and row.status == SMSOutboxMessage.Status.QUEUED:
        transaction.on_commit(lambda message_id=row.pk: submit_sms_work(message_id))
    return row


def enqueue_appointment_request_messages(appointment_request):
    """Queue the visitor acknowledgement and reception notice once per request."""
    date_text = appointment_request.preferred_date.strftime("%d %b %Y")
    time_text = appointment_request.preferred_time.strftime("%H:%M") if appointment_request.preferred_time else "a time to be agreed"
    patient_message = (
        f"Eye Solutions: We received your appointment request for {date_text} at {time_text}. "
        f"Reception will confirm your requested time. Call {CLINIC_PHONE_TEXT} for help."
    )
    patient_recipient = normalise_ghana_phone(appointment_request.phone)
    patient_reason = "The request phone number is not a valid Ghana number." if not valid_ghana_phone(patient_recipient) else ""
    patient_row = _queue_message(
        event_key=f"appointment-request-ack:{appointment_request.pk}",
        event=SMSOutboxMessage.Event.APPOINTMENT_REQUEST_ACK,
        message=patient_message,
        recipient=patient_recipient,
        appointment_request=appointment_request,
        reason=patient_reason,
    )

    from .models import MessagingSecuritySettings

    destination = normalise_ghana_phone(MessagingSecuritySettings.current().appointment_notification_phone)
    notice = (
        f"Eye Solutions: New appointment request #{appointment_request.pk} from "
        f"{appointment_request.contact_name} ({patient_recipient}) for {date_text} at {time_text}. "
        "Review the reception inbox."
    )
    notice_reason = "Appointment notification destination is not configured." if not destination else ""
    staff_row = _queue_message(
        event_key=f"appointment-request-notice:{appointment_request.pk}",
        event=SMSOutboxMessage.Event.APPOINTMENT_REQUEST_NOTICE,
        message=notice,
        recipient=destination,
        appointment_request=appointment_request,
        reason=notice_reason,
    )
    return patient_row, staff_row


def enqueue_appointment_status_message(appointment, event):
    """Queue one patient notice after a confirmation or cancellation succeeds."""
    date_text = appointment.appointment_date.strftime("%d %b %Y")
    time_text = appointment.appointment_time.strftime("%H:%M")
    if event == SMSOutboxMessage.Event.APPOINTMENT_CONFIRMED:
        message = (
            f"Eye Solutions: Your appointment is confirmed for {date_text} at {time_text}. "
            f"For help, call {CLINIC_PHONE_TEXT}."
        )
        key_prefix = "appointment-confirmed"
    elif event == SMSOutboxMessage.Event.APPOINTMENT_CANCELLED:
        message = (
            f"Eye Solutions: Your appointment on {date_text} at {time_text} has been cancelled. "
            f"For help, call {CLINIC_PHONE_TEXT}."
        )
        key_prefix = "appointment-cancelled"
    else:
        raise ValueError("Unsupported appointment SMS event.")
    recipient = normalise_ghana_phone(appointment.patient.phone)
    reason = "The patient's current phone number is not a valid Ghana number." if not valid_ghana_phone(recipient) else ""
    return _queue_message(
        event_key=f"{key_prefix}:{appointment.pk}",
        event=event,
        message=message,
        recipient=recipient,
        patient=appointment.patient,
        appointment=appointment,
        reason=reason,
    )


def _clinic_timezone(clinic):
    try:
        return ZoneInfo(clinic.timezone if clinic else "Africa/Accra")
    except (ZoneInfoNotFoundError, TypeError):
        return ZoneInfo(settings.TIME_ZONE)


def _clinic_datetime(now, clinic):
    return timezone.localtime(now, _clinic_timezone(clinic))


def _renewal_message(patient, due_date, clinic):
    return (
        f"Your glasses review at {CLINIC_BRAND} is due on {due_date:%d %b %Y}. "
        f"Please call {CLINIC_PHONE_TEXT} to arrange a visit."
    )


def enqueue_due_renewals(*, now=None, limit=100):
    """Create at most one grouped patient/date renewal event for due cycles."""
    from optical.models import CollectionRecordLine

    clinic = ClinicConfiguration.active()
    if not clinic or not clinic.glasses_renewal_sms_enabled or limit <= 0:
        return 0
    now = now or timezone.now()
    local_now = _clinic_datetime(now, clinic)
    if local_now.timetz().replace(tzinfo=None) < clinic.glasses_renewal_reminder_time:
        return 0
    oldest = local_now.date() - timedelta(days=clinic.glasses_renewal_catch_up_days)
    candidates = list(
        CollectionRecordLine.objects.active_cycles()
        .filter(renewal_due_date__gte=oldest, renewal_due_date__lte=local_now.date())
        .values_list("collection_record__patient_id", "renewal_due_date")
        .distinct()
        .order_by("renewal_due_date", "collection_record__patient_id")[:limit]
    )
    created = 0
    for patient_id, due_date in candidates:
        from patients.models import Patient

        patient = Patient.objects.get(pk=patient_id)
        event_key = f"glasses-renewal:{patient_id}:{due_date.isoformat()}"
        recipient = normalise_ghana_phone(patient.phone)
        reason = ""
        if not patient.sms_opt_in:
            reason = "Patient has not agreed to receive SMS messages."
        elif not valid_ghana_phone(recipient):
            reason = "The patient's current phone number is not a valid Ghana number."
        row, was_created = SMSOutboxMessage.objects.get_or_create(
            event_key=event_key,
            defaults={
                "patient": patient,
                "event": SMSOutboxMessage.Event.GLASSES_RENEWAL,
                "renewal_due_date": due_date,
                "recipient": recipient if valid_ghana_phone(recipient) else "",
                "message": "" if reason else _renewal_message(patient, due_date, clinic),
                "status": SMSOutboxMessage.Status.SUPPRESSED if reason else SMSOutboxMessage.Status.QUEUED,
                "suppressed_reason": reason,
            },
        )
        if was_created:
            created += 1
    return created


def _renewal_dispatch_state(row, patient, clinic, now):
    """Return (state, detail, recipient, body); state is send, suppress, or defer."""
    from optical.models import CollectionRecordLine

    due_date = row.renewal_due_date
    if not clinic or not clinic.glasses_renewal_sms_enabled or due_date is None:
        return "suppress", "Glasses renewal reminders are not enabled or lack a due date.", "", ""
    local_now = _clinic_datetime(now, clinic)
    oldest = local_now.date() - timedelta(days=clinic.glasses_renewal_catch_up_days)
    if due_date > local_now.date():
        return "defer", "Renewal date has not arrived.", "", ""
    if due_date < oldest:
        return "suppress", "Renewal date is outside the configured catch-up window.", "", ""
    if due_date == local_now.date() and local_now.timetz().replace(tzinfo=None) < clinic.glasses_renewal_reminder_time:
        return "defer", "Configured local reminder time has not arrived.", "", ""
    if not CollectionRecordLine.objects.active_cycles().filter(
        collection_record__patient=patient, renewal_due_date=due_date,
    ).exists():
        return "suppress", "No active glasses cycle remains for this renewal date.", "", ""
    if not patient.sms_opt_in:
        return "suppress", "Patient has not agreed to receive SMS messages.", "", ""
    recipient = normalise_ghana_phone(patient.phone)
    if not valid_ghana_phone(recipient):
        return "suppress", "The patient's current phone number is not a valid Ghana number.", "", ""
    return "send", "", recipient, _renewal_message(patient, due_date, clinic)


def _get_executor():
    global _executor
    with _executor_lock:
        if _executor is None or getattr(_executor, "_shutdown", False):
            _executor = ThreadPoolExecutor(max_workers=WEB_WORKERS, thread_name_prefix="clinic-sms")
        return _executor


def submit_sms_work(message_id):
    """Submit without blocking; a full queue leaves the row for the cron worker."""
    if not _in_flight.acquire(blocking=False):
        return False
    try:
        future = _get_executor().submit(process_outbox_message, message_id)
    except RuntimeError:
        _in_flight.release()
        return False
    future.add_done_callback(lambda _future: _in_flight.release())
    return True


def recover_expired_claims(*, now=None, max_count=None):
    """Never retry a claim that may have reached Arkesel before its worker died."""
    now = now or timezone.now()
    expired = SMSOutboxMessage.objects.filter(
        status=SMSOutboxMessage.Status.SENDING,
        claim_expires_at__lte=now,
    ).order_by("claim_expires_at", "pk")
    if max_count is not None:
        expired_ids = list(expired.values_list("pk", flat=True)[:max_count])
        expired = SMSOutboxMessage.objects.filter(
            pk__in=expired_ids,
            status=SMSOutboxMessage.Status.SENDING,
            claim_expires_at__lte=now,
        )
    return expired.update(
        status=SMSOutboxMessage.Status.UNCERTAIN,
        claim_token=None,
        claim_expires_at=None,
        last_error="Worker claim expired; reconcile with Arkesel before retrying.",
        updated_at=now,
    )


def claim_outbox_message(message_id, *, now=None):
    """Database compare-and-set claim. Conditional UPDATE works on SQLite and PostgreSQL."""
    now = now or timezone.now()
    token = uuid4()
    due = SMSOutboxMessage.objects.filter(
        pk=message_id,
        status=SMSOutboxMessage.Status.QUEUED,
    ).filter(Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now))
    updated = 0
    for attempt in range(4):
        try:
            updated = due.update(
                status=SMSOutboxMessage.Status.SENDING,
                claim_token=token,
                claim_expires_at=now + CLAIM_TTL,
                updated_at=now,
            )
            break
        except OperationalError as exc:
            # SQLite shared-cache tests/deployments can briefly report a table
            # lock under simultaneous web/cron writes. Retry the compare-and-
            # set briefly; if still busy, cron can safely claim it later.
            if "locked" not in str(exc).lower() or attempt == 3:
                logger.info("SMS outbox claim deferred after database contention: %s", type(exc).__name__)
                return None
            time.sleep(0.02 * (attempt + 1))
    return token if updated == 1 else None


def _complete_claim(message_id, token, *, status, now=None, **fields):
    now = now or timezone.now()
    values = {
        "status": status,
        "claim_token": None,
        "claim_expires_at": None,
        "next_attempt_at": None,
        "updated_at": now,
        **fields,
    }
    return SMSOutboxMessage.objects.filter(
        pk=message_id,
        status=SMSOutboxMessage.Status.SENDING,
        claim_token=token,
    ).update(**values) == 1


def _process_result(row, token, result):
    now = timezone.now()
    if result.outcome == "accepted":
        _complete_claim(
            row.pk,
            token,
            status=SMSOutboxMessage.Status.ACCEPTED,
            now=now,
            provider=result.provider,
            provider_reference=result.provider_reference,
            accepted_at=now,
            last_error="",
        )
    elif result.outcome == "rejected":
        _complete_claim(
            row.pk,
            token,
            status=SMSOutboxMessage.Status.REJECTED,
            now=now,
            provider=result.provider,
            last_error=result.detail[:240],
        )
    elif result.outcome == "uncertain":
        _complete_claim(
            row.pk,
            token,
            status=SMSOutboxMessage.Status.UNCERTAIN,
            now=now,
            provider=result.provider,
            last_error=result.detail[:240],
        )
    else:
        attempts = SMSOutboxMessage.objects.filter(pk=row.pk, claim_token=token).values_list("attempts", flat=True).first() or 0
        if attempts >= MAX_ATTEMPTS:
            _complete_claim(
                row.pk,
                token,
                status=SMSOutboxMessage.Status.REJECTED,
                now=now,
                provider=result.provider,
                attempts=attempts,
                last_error=f"Safe retry limit reached: {result.detail}"[:240],
            )
        else:
            delay = min(RETRY_MAX_SECONDS, RETRY_BASE_SECONDS * (2 ** (attempts - 1)))
            _complete_claim(
                row.pk,
                token,
                status=SMSOutboxMessage.Status.QUEUED,
                now=now,
                provider=result.provider,
                attempts=attempts,
                next_attempt_at=now + timedelta(seconds=delay),
                last_error=result.detail[:240],
            )


def process_outbox_message(message_id):
    """Claim, validate the current recipient, then send outside transactions."""
    close_old_connections()
    try:
        token = claim_outbox_message(message_id)
        if token is None:
            return None
        row = SMSOutboxMessage.objects.select_related(
            "patient", "appointment_request", "appointment", "appointment__patient", "security_challenge__user",
        ).get(pk=message_id)
        clinic = ClinicConfiguration.active()
        if row.event == SMSOutboxMessage.Event.GLASSES_RENEWAL:
            patient = row.patient
            state, detail, recipient, message = _renewal_dispatch_state(row, patient, clinic, timezone.now())
            if state == "defer":
                due_date = row.renewal_due_date
                local_now = _clinic_datetime(timezone.now(), clinic)
                if due_date and due_date > local_now.date():
                    next_local = datetime.combine(due_date, clinic.glasses_renewal_reminder_time, tzinfo=_clinic_timezone(clinic))
                else:
                    next_local = datetime.combine(local_now.date(), clinic.glasses_renewal_reminder_time, tzinfo=_clinic_timezone(clinic))
                _complete_claim(
                    row.pk, token, status=SMSOutboxMessage.Status.QUEUED,
                    next_attempt_at=next_local.astimezone(timezone.get_current_timezone()),
                    last_error=detail,
                )
                return "deferred"
            if state == "suppress":
                _complete_claim(
                    row.pk, token, status=SMSOutboxMessage.Status.SUPPRESSED,
                    suppressed_reason=detail,
                )
                return SMSOutboxMessage.Status.SUPPRESSED
        elif row.event == SMSOutboxMessage.Event.PATIENT_WELCOME:
            patient = row.patient
            if not patient:
                _complete_claim(
                    row.pk, token, status=SMSOutboxMessage.Status.SUPPRESSED,
                    suppressed_reason="The patient record is no longer available.",
                )
                return SMSOutboxMessage.Status.SUPPRESSED
            recipient = normalise_ghana_phone(patient.phone)
            if not valid_ghana_phone(recipient):
                _complete_claim(
                    row.pk, token, status=SMSOutboxMessage.Status.SUPPRESSED,
                    suppressed_reason="The patient's current phone number is not a valid Ghana number.",
                )
                return SMSOutboxMessage.Status.SUPPRESSED
            message = (
                f"Welcome to {CLINIC_BRAND}. Your patient number is {patient.patient_number}. "
                "For appointments, call 030 266 4363 or 0550719972."
            )
        elif row.event == SMSOutboxMessage.Event.APPOINTMENT_REQUEST_ACK:
            if not row.appointment_request:
                _complete_claim(
                    row.pk, token, status=SMSOutboxMessage.Status.SUPPRESSED,
                    suppressed_reason="The appointment request is no longer available.",
                )
                return SMSOutboxMessage.Status.SUPPRESSED
            recipient = normalise_ghana_phone(row.appointment_request.phone)
            message = row.message
        elif row.event == SMSOutboxMessage.Event.APPOINTMENT_REQUEST_NOTICE:
            recipient = normalise_ghana_phone(row.recipient)
            message = row.message
        elif row.event == SMSOutboxMessage.Event.SECURITY_CODE:
            challenge = row.security_challenge
            if not challenge or challenge.used_at or challenge.invalidated_at or challenge.code_verified_at or challenge.expires_at <= timezone.now():
                _complete_claim(
                    row.pk, token, status=SMSOutboxMessage.Status.SUPPRESSED,
                    suppressed_reason="The security code is no longer valid.",
                )
                return SMSOutboxMessage.Status.SUPPRESSED
            user = challenge.user
            if not user.is_active or (
                challenge.purpose == SecurityCodeChallenge.Purpose.PASSWORD_RESET
                and normalise_ghana_phone(user.phone) != challenge.phone
            ):
                _complete_claim(
                    row.pk, token, status=SMSOutboxMessage.Status.SUPPRESSED,
                    suppressed_reason="The account or verified phone changed before delivery.",
                )
                return SMSOutboxMessage.Status.SUPPRESSED
            if challenge.purpose == SecurityCodeChallenge.Purpose.PASSWORD_RESET and not user.phone_verified_at:
                _complete_claim(
                    row.pk, token, status=SMSOutboxMessage.Status.SUPPRESSED,
                    suppressed_reason="The recovery phone is not verified.",
                )
                return SMSOutboxMessage.Status.SUPPRESSED
            code = derive_security_code(challenge.pk)
            if not check_password(code, challenge.code_hash):
                _complete_claim(
                    row.pk, token, status=SMSOutboxMessage.Status.SUPPRESSED,
                    suppressed_reason="The queued security code could not be verified.",
                )
                return SMSOutboxMessage.Status.SUPPRESSED
            recipient = challenge.phone
            if challenge.purpose == SecurityCodeChallenge.Purpose.PASSWORD_RESET:
                message = f"Eye Solutions password reset code: {code}. It expires in 5 minutes. If you didn’t request it, ignore this message."
            else:
                message = f"Eye Solutions recovery phone verification code: {code}. It expires in 5 minutes."
        elif row.event in {SMSOutboxMessage.Event.APPOINTMENT_CONFIRMED, SMSOutboxMessage.Event.APPOINTMENT_CANCELLED}:
            appointment = row.appointment
            patient = appointment.patient if appointment else row.patient
            if not patient:
                _complete_claim(
                    row.pk, token, status=SMSOutboxMessage.Status.SUPPRESSED,
                    suppressed_reason="The appointment patient record is no longer available.",
                )
                return SMSOutboxMessage.Status.SUPPRESSED
            recipient = normalise_ghana_phone(patient.phone)
            message = row.message
        else:
            _complete_claim(
                row.pk, token, status=SMSOutboxMessage.Status.SUPPRESSED,
                suppressed_reason="The SMS event is not supported.",
            )
            return SMSOutboxMessage.Status.SUPPRESSED

        if not valid_ghana_phone(recipient):
            _complete_claim(
                row.pk, token, status=SMSOutboxMessage.Status.SUPPRESSED,
                suppressed_reason="Recipient is not a valid Ghana phone number.",
            )
            return SMSOutboxMessage.Status.SUPPRESSED
        if not message:
            _complete_claim(
                row.pk, token, status=SMSOutboxMessage.Status.SUPPRESSED,
                suppressed_reason="The SMS message body is unavailable.",
            )
            return SMSOutboxMessage.Status.SUPPRESSED
        update_fields = {
            "recipient": recipient,
            "attempts": F("attempts") + 1,
            "updated_at": timezone.now(),
        }
        if row.event != SMSOutboxMessage.Event.SECURITY_CODE:
            update_fields["message"] = message
        changed = SMSOutboxMessage.objects.filter(
            pk=row.pk,
            status=SMSOutboxMessage.Status.SENDING,
            claim_token=token,
        ).update(**update_fields)
        if not changed:
            return None
        row.recipient = recipient
        row.message = message
        sender = (
            clinic.sms_sender_name
            if clinic else ""
        ) or (
            getattr(settings, "ARKESEL_SENDER_ID", "")
            or getattr(settings, "ARKESSEL_SENDER_ID", "")
        )
        try:
            result = send_sms(recipient=recipient, message=message, sender=sender)
        except Exception as exc:
            logger.warning("Unexpected SMS worker failure (%s); delivery outcome is uncertain.", type(exc).__name__)
            result = type("SMSWorkerResult", (), {
                "outcome": "uncertain",
                "provider": "arkesel",
                "detail": "Worker failed after starting the provider call; reconcile before retrying.",
                "provider_reference": "",
            })()
        _process_result(row, token, result)
        return result.outcome
    finally:
        close_old_connections()


def retry_after_reconciliation(message_id, *, actor):
    """Queue an uncertain event only after a staff member confirms no send exists."""
    now = timezone.now()
    with transaction.atomic():
        updated = SMSOutboxMessage.objects.filter(
            pk=message_id,
            status=SMSOutboxMessage.Status.UNCERTAIN,
        ).update(
            status=SMSOutboxMessage.Status.QUEUED,
            next_attempt_at=now,
            last_error="Staff checked provider history and confirmed no accepted message exists.",
            updated_at=now,
        )
        if updated:
            row = SMSOutboxMessage.objects.get(pk=message_id)
            from .services import log_event

            log_event(
                actor=actor,
                action="sms.uncertain_reconciled_safe_to_retry",
                resource=row,
                metadata={"event": row.event, "attempts": row.attempts},
            )
            transaction.on_commit(lambda: submit_sms_work(message_id))
    return updated == 1


def _verify_arkesel_signature(query_params, timestamp, signature_header, secret, *, now=None):
    if not timestamp.isdigit() or not secret:
        return False
    now = now or time.time()
    if abs(int(now) - int(timestamp)) > 300:
        return False
    payload = {key: query_params[key] for key in sorted(query_params)}
    canonical = json.dumps(payload, separators=(",", ":"), ensure_ascii=True)
    signed = f"{timestamp}.{canonical}".encode("utf-8")
    digest = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    signatures = [part.strip()[3:] for part in signature_header.split(",") if part.strip().startswith("v1=")]
    return any(hmac.compare_digest(digest, candidate) for candidate in signatures)


def record_arkesel_delivery_report(*, query_params, timestamp, signature_header, event_id):
    """Persist signed provider delivery reports; unverified callbacks are ignored."""
    secret = getattr(settings, "ARKESEL_WEBHOOK_SECRET", "")
    if not _verify_arkesel_signature(query_params, timestamp, signature_header, secret):
        return None
    if set(query_params) != {"sms_id", "status"} or not event_id:
        return None
    sms_id = query_params.get("sms_id", "")
    provider_status = query_params.get("status", "").upper()
    if not sms_id or provider_status not in {"DELIVERED", "SUBMITTED", "PROHIBITED", "QUEUED", "NOT_DELIVERED", "EXPIRED"}:
        return None

    with transaction.atomic():
        row = SMSOutboxMessage.objects.select_for_update().filter(
            provider="arkesel", provider_reference=sms_id,
        ).first()
        if not row:
            return False
        _, created = SMSDeliveryReport.objects.get_or_create(
            provider_event_id=event_id,
            defaults={"message": row, "provider_status": provider_status},
        )
        if not created:
            return True
        if row.status not in {SMSOutboxMessage.Status.ACCEPTED, SMSOutboxMessage.Status.UNCERTAIN}:
            return True
        if provider_status == "DELIVERED":
            row.status = SMSOutboxMessage.Status.DELIVERED
            row.delivered_at = timezone.now()
            row.last_error = ""
            row.save(update_fields=["status", "delivered_at", "last_error", "updated_at"])
        elif provider_status in {"PROHIBITED", "NOT_DELIVERED", "EXPIRED"}:
            row.status = SMSOutboxMessage.Status.REJECTED
            row.last_error = f"Arkesel delivery report: {provider_status}."
            row.save(update_fields=["status", "last_error", "updated_at"])
    return True
