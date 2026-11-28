"""Provider, outbox, recovery, and signed-delivery behavior."""

import hashlib
import hmac
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from unittest.mock import Mock, patch
from uuid import uuid4

import requests
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.db import close_old_connections, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffRole
from patients.forms import PatientForm
from patients.models import Patient
from patients.registration import register_patient

from .models import AuditLog, ClinicConfiguration, SMSDeliveryReport, SMSOutboxMessage
from .services import SMSResult, send_sms
from .sms import claim_outbox_message, process_outbox_message, record_arkesel_delivery_report
from .test_helpers import ClinicTestCase


def registration_data(*, key=None, sms_opt_in="on", first_name="Ama", phone="0245554321"):
    return {
        "first_name": first_name,
        "middle_name": "",
        "last_name": "Mensah",
        "date_of_birth": "1992-03-04",
        "gender": "female",
        "phone": phone,
        "alternative_phone": "",
        "email": "ama@example.com",
        "sms_opt_in": sms_opt_in,
        "national_id": "",
        "occupation": "",
        "address": "",
        "city": "",
        "region": "",
        "emergency_contact_name": "",
        "emergency_contact_relationship": "",
        "emergency_contact_phone": "",
        "registration_key": str(key or uuid4()),
    }


class ArkeselProviderTests(ClinicTestCase):
    @override_settings(ARKESEL_API_KEY="test-api-key", ARKESEL_SENDER_ID="Clinic", SMS_PROVIDER="arkesel")
    @patch("clinic.services.requests.post")
    def test_v2_send_uses_header_and_e164_json_and_captures_reference(self, post):
        response = Mock(status_code=200)
        response.json.return_value = {"status": "success", "data": {"id": "msg-123"}}
        post.return_value = response

        result = send_sms(recipient="024 555 4321", message="Welcome", sender="EyeCare")

        self.assertEqual(result.outcome, "accepted")
        self.assertEqual(result.provider_reference, "msg-123")
        args, kwargs = post.call_args
        self.assertEqual(args[0], "https://sms.arkesel.com/api/v2/sms/send")
        self.assertEqual(kwargs["headers"]["api-key"], "test-api-key")
        self.assertEqual(kwargs["json"], {"sender": "EyeCare", "message": "Welcome", "recipients": ["+233245554321"]})
        self.assertEqual(kwargs["timeout"], (3.05, 10))

    @override_settings(ARKESEL_API_KEY="test-api-key", ARKESEL_SENDER_ID="Clinic", SMS_PROVIDER="arkesel")
    @patch("clinic.services.requests.post")
    def test_http_200_provider_rejection_is_not_accepted(self, post):
        response = Mock(status_code=200)
        response.json.return_value = {"status": "error", "message": "Rejected"}
        post.return_value = response
        result = send_sms(recipient="0245554321", message="Welcome")
        self.assertEqual(result.outcome, "rejected")
        self.assertFalse(result.provider_reference)

    @override_settings(ARKESEL_API_KEY="test-api-key", ARKESEL_SENDER_ID="Clinic", SMS_PROVIDER="arkesel")
    @patch("clinic.services.requests.post", side_effect=requests.ConnectTimeout)
    def test_connect_timeout_is_a_known_safe_retry(self, _post):
        result = send_sms(recipient="0245554321", message="Welcome")
        self.assertEqual(result.outcome, "retryable")

    @override_settings(ARKESEL_API_KEY="test-api-key", ARKESEL_SENDER_ID="Clinic", SMS_PROVIDER="arkesel")
    @patch("clinic.services.requests.post", side_effect=requests.ReadTimeout)
    def test_read_timeout_is_uncertain(self, _post):
        result = send_sms(recipient="0245554321", message="Welcome")
        self.assertEqual(result.outcome, "uncertain")

    @override_settings(ARKESEL_API_KEY="test-api-key", ARKESEL_SENDER_ID="Clinic", SMS_PROVIDER="arkesel")
    @patch("clinic.services.requests.post")
    def test_invalid_ghana_phone_is_rejected_without_http(self, post):
        result = send_sms(recipient="+2332455", message="Welcome")
        self.assertEqual(result.outcome, "rejected")
        post.assert_not_called()


class SMSOutboxFlowTests(ClinicTestCase):
    def _register(self, **kwargs):
        form = PatientForm(data=registration_data(**kwargs))
        self.assertTrue(form.is_valid(), form.errors)
        return register_patient(form=form, actor=self.receptionist)

    def test_registration_audit_and_one_queued_welcome_share_the_transaction(self):
        with patch("clinic.sms.submit_sms_work") as submit, self.captureOnCommitCallbacks(execute=True):
            patient, created = self._register()
        self.assertTrue(created)
        outbox = SMSOutboxMessage.objects.get(patient=patient)
        self.assertEqual(outbox.event_key, f"patient-welcome:{patient.pk}")
        self.assertEqual(outbox.status, SMSOutboxMessage.Status.QUEUED)
        self.assertEqual(outbox.message, f"Welcome to Eye Solutions. Your patient number is {patient.patient_number}. For appointments, call 030 266 4363 or 0550719972.")
        self.assertTrue(AuditLog.objects.filter(action="patient.created", resource_id=str(patient.pk)).exists())
        submit.assert_called_once_with(outbox.pk)

    def test_registration_welcome_is_sent_even_when_renewal_sms_opt_in_is_off(self):
        with patch("clinic.sms.submit_sms_work") as submit:
            patient, _ = self._register(sms_opt_in="")
        outbox = SMSOutboxMessage.objects.get(patient=patient)
        self.assertEqual(outbox.status, SMSOutboxMessage.Status.QUEUED)
        self.assertEqual(outbox.message, f"Welcome to Eye Solutions. Your patient number is {patient.patient_number}. For appointments, call 030 266 4363 or 0550719972.")
        submit.assert_not_called()

    def test_rolled_back_registration_has_no_patient_audit_or_outbox(self):
        data = registration_data()
        form = PatientForm(data=data)
        self.assertTrue(form.is_valid(), form.errors)
        key = form.cleaned_data["registration_key"]
        before_audits = AuditLog.objects.filter(action="patient.created").count()
        with patch("clinic.sms.submit_sms_work") as submit:
            with self.assertRaisesRegex(RuntimeError, "rollback"):
                with transaction.atomic():
                    register_patient(form=form, actor=self.receptionist)
                    raise RuntimeError("rollback")
        self.assertFalse(Patient.objects.filter(registration_key=key).exists())
        self.assertFalse(SMSOutboxMessage.objects.filter(event_key__contains=str(key)).exists())
        self.assertEqual(AuditLog.objects.filter(action="patient.created").count(), before_audits)
        submit.assert_not_called()

    def test_patient_form_resubmission_and_edit_do_not_create_more_welcomes(self):
        self.client.force_login(self.receptionist)
        key = uuid4()
        data = registration_data(key=key)
        with patch("clinic.sms.submit_sms_work") as submit, self.captureOnCommitCallbacks(execute=True):
            first = self.client.post(reverse("patients:create"), data)
            repeated = self.client.post(reverse("patients:create"), data)
        self.assertEqual(first.status_code, 302)
        self.assertEqual(repeated.status_code, 302)
        patient = Patient.objects.get(registration_key=key)
        self.assertEqual(SMSOutboxMessage.objects.filter(patient=patient).count(), 1)
        self.assertEqual(submit.call_count, 1)

        edit_data = registration_data(key=uuid4(), sms_opt_in="", first_name=patient.first_name, phone=patient.phone)
        edit_data.pop("registration_key")
        edit = self.client.post(reverse("patients:update", args=[patient.pk]), edit_data)
        self.assertEqual(edit.status_code, 302)
        self.assertFalse(Patient.objects.get(pk=patient.pk).sms_opt_in)
        self.assertEqual(SMSOutboxMessage.objects.filter(patient=patient).count(), 1)

    def test_worker_rechecks_current_phone_and_consent(self):
        patient, _ = self._register()
        patient.phone = "0247000999"
        patient.save()
        with patch("clinic.sms.send_sms", return_value=SMSResult("accepted", "arkesel", "accepted", "msg-44")) as send:
            process_outbox_message(SMSOutboxMessage.objects.get(patient=patient).pk)
        send.assert_called_once()
        self.assertEqual(send.call_args.kwargs["recipient"], "+233247000999")
        self.assertEqual(send.call_args.kwargs["message"], f"Welcome to Eye Solutions. Your patient number is {patient.patient_number}. For appointments, call 030 266 4363 or 0550719972.")
        row = SMSOutboxMessage.objects.get(patient=patient)
        self.assertEqual(row.recipient, "+233247000999")
        self.assertEqual(row.status, SMSOutboxMessage.Status.ACCEPTED)
        self.assertEqual(row.provider_reference, "msg-44")
        self.assertIsNone(row.delivered_at)

        patient.sms_opt_in = False
        patient.save()
        row.status = SMSOutboxMessage.Status.QUEUED
        row.provider_reference = ""
        row.save(update_fields=["status", "provider_reference"])
        with patch("clinic.sms.send_sms", return_value=SMSResult("accepted", "arkesel", "accepted", "msg-45")) as send:
            process_outbox_message(row.pk)
        send.assert_called_once()
        row.refresh_from_db()
        self.assertEqual(row.status, SMSOutboxMessage.Status.ACCEPTED)

    @override_settings(ARKESEL_API_KEY="test-api-key", ARKESEL_SENDER_ID="Clinic", SMS_PROVIDER="arkesel")
    @patch("clinic.services.requests.post")
    def test_http_200_rejection_is_recorded_as_rejected(self, post):
        patient, _ = self._register()
        response = Mock(status_code=200)
        response.json.return_value = {"status": "error"}
        post.return_value = response
        row = SMSOutboxMessage.objects.get(patient=patient)
        process_outbox_message(row.pk)
        row.refresh_from_db()
        self.assertEqual(row.status, SMSOutboxMessage.Status.REJECTED)
        self.assertEqual(row.attempts, 1)

    def test_uncertain_timeout_requires_manual_reconciliation_before_retry(self):
        patient, _ = self._register()
        row = SMSOutboxMessage.objects.get(patient=patient)
        with patch("clinic.sms.send_sms", return_value=SMSResult("uncertain", "arkesel", "Provider response timed out.")):
            process_outbox_message(row.pk)
        row.refresh_from_db()
        self.assertEqual(row.status, SMSOutboxMessage.Status.UNCERTAIN)
        with patch("clinic.sms.submit_sms_work") as submit, self.captureOnCommitCallbacks(execute=True):
            self.assertTrue(retry_after_reconciliation_for_test(row.pk, self.receptionist))
        row.refresh_from_db()
        self.assertEqual(row.status, SMSOutboxMessage.Status.QUEUED)
        self.assertEqual(row.attempts, 1)
        submit.assert_called_once_with(row.pk)

    def test_expired_worker_claim_becomes_uncertain_and_is_not_retried_by_cron(self):
        patient, _ = self._register()
        row = SMSOutboxMessage.objects.get(patient=patient)
        row.status = SMSOutboxMessage.Status.SENDING
        row.claim_token = uuid4()
        row.claim_expires_at = timezone.now() - timedelta(seconds=1)
        row.save(update_fields=["status", "claim_token", "claim_expires_at"])
        with patch("clinic.sms.send_sms") as send:
            call_command("process_clinic_sms", batch_size=1)
        row.refresh_from_db()
        self.assertEqual(row.status, SMSOutboxMessage.Status.UNCERTAIN)
        send.assert_not_called()

    def test_cron_dry_run_is_read_only_and_normal_run_recovers_queued_work(self):
        patient, _ = self._register()
        row = SMSOutboxMessage.objects.get(patient=patient)
        with patch("clinic.sms.send_sms") as send:
            call_command("process_clinic_sms", batch_size=1, dry_run=True)
            row.refresh_from_db()
            self.assertEqual(row.status, SMSOutboxMessage.Status.QUEUED)
            send.assert_not_called()

            send.return_value = SMSResult("accepted", "arkesel", "accepted", "msg-recovered")
            call_command("process_clinic_sms", batch_size=1)
        row.refresh_from_db()
        self.assertEqual(row.status, SMSOutboxMessage.Status.ACCEPTED)
        self.assertEqual(row.provider_reference, "msg-recovered")
        self.assertEqual(row.attempts, 1)

    @override_settings(ARKESEL_WEBHOOK_SECRET="webhook-test-secret")
    def test_only_signed_provider_report_records_delivery_and_duplicate_is_idempotent(self):
        patient, _ = self._register()
        row = SMSOutboxMessage.objects.get(patient=patient)
        row.status = SMSOutboxMessage.Status.ACCEPTED
        row.provider_reference = "msg-delivered"
        row.save(update_fields=["status", "provider_reference"])
        query = {"sms_id": "msg-delivered", "status": "DELIVERED"}
        timestamp = str(int(time.time()))
        canonical = json.dumps(query, separators=(",", ":"), ensure_ascii=True)
        digest = hmac.new(b"webhook-test-secret", f"{timestamp}.{canonical}".encode(), hashlib.sha256).hexdigest()

        self.assertIsNone(record_arkesel_delivery_report(query_params=query, timestamp=timestamp, signature_header="v1=bad", event_id="event-bad"))
        row.refresh_from_db()
        self.assertEqual(row.status, SMSOutboxMessage.Status.ACCEPTED)
        self.assertTrue(record_arkesel_delivery_report(query_params=query, timestamp=timestamp, signature_header=f"v1={digest}", event_id="event-1"))
        self.assertTrue(record_arkesel_delivery_report(query_params=query, timestamp=timestamp, signature_header=f"v1={digest}", event_id="event-1"))
        row.refresh_from_db()
        self.assertEqual(row.status, SMSOutboxMessage.Status.DELIVERED)
        self.assertIsNotNone(row.delivered_at)
        self.assertEqual(SMSDeliveryReport.objects.filter(message=row).count(), 1)

    def test_communication_history_is_permission_controlled_and_masks_recipient(self):
        patient, _ = self._register()
        self.client.force_login(self.receptionist)
        response = self.client.get(reverse("clinic:sms_history"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "+233••••321")
        self.assertNotContains(response, "+233245554321")
        self.assertNotContains(response, f"Welcome to {self.configuration.name}")
        self.client.force_login(self.accountant)
        self.assertEqual(self.client.get(reverse("clinic:sms_history")).status_code, 403)


def retry_after_reconciliation_for_test(message_id, actor):
    from .sms import retry_after_reconciliation

    return retry_after_reconciliation(message_id, actor=actor)


class SMSClaimRaceTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        ClinicConfiguration.objects.create(name="Claim Test Clinic", address="Road", city="Accra", phone="0240000000")
        patient = Patient.objects.create(
            first_name="Ama", last_name="Mensah", date_of_birth=date(1992, 3, 4),
            gender=Patient.Gender.FEMALE, phone="0245554321", sms_opt_in=True,
        )
        self.row = SMSOutboxMessage.objects.create(
            patient=patient, event=SMSOutboxMessage.Event.PATIENT_WELCOME,
            event_key=f"patient-welcome:{patient.pk}", recipient="+233245554321",
            message="Welcome", status=SMSOutboxMessage.Status.QUEUED,
        )

    def test_web_thread_and_cron_cannot_claim_the_same_outbox_event(self):
        barrier = threading.Barrier(2)

        def contender():
            close_old_connections()
            try:
                barrier.wait(timeout=2)
                return claim_outbox_message(self.row.pk)
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            claims = list(pool.map(lambda _index: contender(), range(2)))
        self.assertEqual(sum(token is not None for token in claims), 1)
        self.row.refresh_from_db()
        self.assertEqual(self.row.status, SMSOutboxMessage.Status.SENDING)


class AsyncRegistrationWorkerTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        call_command("setup_clinic_roles", verbosity=0)
        ClinicConfiguration.objects.create(name="Accra Eye Clinic", address="1 Clinic Road", city="Accra", phone="0240000000")
        User = get_user_model()
        self.receptionist = User.objects.create_user(username="sms-reception", password="SafePass-482!", role=StaffRole.RECEPTIONIST)
        self.receptionist.groups.add(Group.objects.get(name=StaffRole.RECEPTIONIST))

    def test_registration_response_does_not_wait_for_slow_provider_and_timeout_stays_uncertain(self):
        self.client.force_login(self.receptionist)
        started = threading.Event()
        release = threading.Event()

        def slow_provider(**_kwargs):
            started.set()
            release.wait(timeout=3)
            raise requests.ReadTimeout()

        data = registration_data(first_name="Slow", phone="0247000111")
        with patch("clinic.sms.send_sms", side_effect=slow_provider):
            response = self.client.post(reverse("patients:create"), data)
            self.assertEqual(response.status_code, 302)
            self.assertTrue(started.wait(timeout=2))
            self.assertFalse(release.is_set())
            row = SMSOutboxMessage.objects.get(patient__first_name="Slow")
            self.assertEqual(row.status, SMSOutboxMessage.Status.SENDING)
            release.set()
            deadline = time.time() + 2
            while time.time() < deadline:
                row.refresh_from_db()
                if row.status == SMSOutboxMessage.Status.UNCERTAIN:
                    break
                time.sleep(0.01)
        row.refresh_from_db()
        self.assertEqual(row.status, SMSOutboxMessage.Status.UNCERTAIN)
