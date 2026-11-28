from datetime import timedelta
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from clinic.test_helpers import ClinicTestCase
from clinic.models import MessagingSecuritySettings, SMSOutboxMessage
from clinic.services import SMSResult
from clinic.sms import enqueue_appointment_request_messages, enqueue_appointment_status_message, process_outbox_message
from visits.models import Visit

from .forms import AppointmentForm
from .models import Appointment, AppointmentRequest


class AppointmentTests(ClinicTestCase):
    def test_appointment_form_uses_sectioned_layout(self):
        self.client.force_login(self.receptionist)
        response = self.client.get(reverse("appointment:create"))
        self.assertContains(response, "Appointment details")
        self.assertContains(response, "Visit information")
        self.assertContains(response, 'class="panel form-card"', html=False)

    def test_appointment_schedule_uses_shared_data_table(self):
        self.client.force_login(self.receptionist)
        response = self.client.get(reverse("appointment:list"))
        self.assertContains(response, "Appointment schedule")
        self.assertContains(response, 'class="data-table"', html=False)

    def test_appointment_has_reference_and_patient(self):
        appointment = self.make_appointment()
        self.assertEqual(appointment.reference, "APT-000001")
        self.assertEqual(appointment.patient.first_name, "Akosua")

    def test_past_appointment_is_rejected(self):
        appointment = self.make_appointment()
        appointment.appointment_date = timezone.localdate() - timedelta(days=1)
        with self.assertRaises(ValidationError):
            appointment.full_clean()

    def test_non_clinician_cannot_be_practitioner(self):
        appointment = self.make_appointment()
        appointment.practitioner = self.receptionist
        with self.assertRaises(ValidationError):
            appointment.full_clean()

    def test_double_booked_practitioner_is_rejected(self):
        appointment = self.make_appointment()
        another_patient = self.make_patient(first_name="Kofi", phone="0247777778")
        form = AppointmentForm(data={"patient": another_patient.pk, "appointment_date": appointment.appointment_date, "appointment_time": "09:00", "practitioner": self.clinician.pk, "appointment_type": "eye_exam", "reason": "", "notes": ""})
        self.assertFalse(form.is_valid())

    def test_receptionist_can_schedule_appointment(self):
        patient = self.make_patient()
        self.client.force_login(self.receptionist)
        response = self.client.post(reverse("appointment:create"), {"patient": patient.pk, "appointment_date": timezone.localdate() + timedelta(days=2), "appointment_time": "10:30", "practitioner": self.clinician.pk, "appointment_type": "eye_exam", "reason": "Blurred vision", "notes": ""})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Appointment.objects.get(patient=patient).reason, "Blurred vision")

    def test_appointment_modal_preserves_form_errors_and_corrected_submission(self):
        patient = self.make_patient()
        self.client.force_login(self.receptionist)
        url = reverse("appointment:create")
        base = {"patient": patient.pk, "patient_search": patient.full_name, "appointment_time": "10:30", "practitioner": self.clinician.pk, "appointment_type": "eye_exam", "reason": "Review", "notes": ""}
        response = self.client.post(url, base, headers={"HX-Request": "true"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This field is required.")
        self.assertContains(response, 'data-modal-form')

        response = self.client.post(url, {**base, "appointment_date": timezone.localdate() + timedelta(days=2)}, headers={"HX-Request": "true"})
        self.assertEqual(response.status_code, 204)
        self.assertEqual(Appointment.objects.count(), 1)

    def test_appointment_status_only_allows_transitions_from_current_state(self):
        appointment = self.make_appointment(status=Appointment.Status.COMPLETED)
        self.client.force_login(self.receptionist)
        self.client.post(reverse("appointment:status", args=[appointment.pk]), {"status": Appointment.Status.CANCELLED})
        appointment.refresh_from_db()
        self.assertEqual(appointment.status, Appointment.Status.COMPLETED)

    def test_appointment_pagination_preserves_selected_date_and_status(self):
        date = timezone.localdate() + timedelta(days=1)
        for index in range(21):
            self.make_appointment(appointment_date=date, appointment_time="09:00", practitioner=None, status=Appointment.Status.SCHEDULED)
        self.client.force_login(self.receptionist)
        response = self.client.get(reverse("appointment:list"), {"date": date.isoformat(), "status": "scheduled", "page": "1"})
        self.assertEqual(response.context["pagination_query"], f"date={date.isoformat()}&status=scheduled")
        self.assertIn("page=2", response.content.decode())
        self.assertIn(date.isoformat(), response.content.decode())
        self.assertIn("status=scheduled", response.content.decode())

    def test_receptionist_can_change_appointment_status(self):
        appointment = self.make_appointment()
        self.client.force_login(self.receptionist)
        response = self.client.post(reverse("appointment:status", args=[appointment.pk]), {"status": "confirmed"})
        self.assertEqual(response.status_code, 302)
        appointment.refresh_from_db()
        self.assertEqual(appointment.status, Appointment.Status.CONFIRMED)

    def test_check_in_creates_exactly_one_visit(self):
        appointment = self.make_appointment()
        self.client.force_login(self.receptionist)
        response = self.client.post(reverse("appointment:check_in", args=[appointment.pk]))
        self.assertEqual(response.status_code, 302)
        appointment.refresh_from_db()
        self.assertEqual(appointment.status, Appointment.Status.CHECKED_IN)
        self.assertEqual(Visit.objects.get(appointment=appointment).patient, appointment.patient)
        self.client.post(reverse("appointment:check_in", args=[appointment.pk]))
        self.assertEqual(Visit.objects.filter(appointment=appointment).count(), 1)

    def test_accountant_cannot_check_in_appointment(self):
        appointment = self.make_appointment()
        self.client.force_login(self.accountant)
        self.assertEqual(self.client.post(reverse("appointment:check_in", args=[appointment.pk])).status_code, 403)


class PublicClinicWebsiteTests(ClinicTestCase):
    def _request_data(self, **overrides):
        data = {
            "contact_name": "Mabel Asante",
            "phone": "024 700 1122",
            "email": "mabel@example.com",
            "preferred_service": "Eye examination",
            "preferred_date": (timezone.localdate() + timedelta(days=3)).isoformat(),
            "preferred_time": "10:30",
        }
        data.update(overrides)
        return data

    def _schedule_data(self, **overrides):
        data = {
            "appointment_date": (timezone.localdate() + timedelta(days=3)).isoformat(),
            "appointment_time": "10:30",
            "practitioner": self.clinician.pk,
            "appointment_type": Appointment.AppointmentType.GENERAL_EYE_EXAM,
        }
        data.update(overrides)
        return data

    def test_public_site_and_dashboard_have_separate_named_routes(self):
        self.assertEqual(reverse("dashboard:home"), "/dashboard/")
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertContains(home, "Eye Solutions")
        self.assertContains(home, "1 Clinic Road")
        self.assertContains(home, "viewport")
        self.assertNotContains(home, "Streamline Care")
        self.assertNotContains(home, "leading hospitals")
        response = self.client.get(reverse("dashboard:home"))
        self.assertRedirects(response, f"{reverse('accounts:login')}?next=/dashboard/", fetch_redirect_response=False)

    def test_public_sections_and_legacy_booking_links(self):
        for name in ("services", "about", "contact", "request_appointment"):
            response = self.client.get(reverse(f"public_site:{name}"))
            self.assertEqual(response.status_code, 200)
        self.assertContains(self.client.get(reverse("public_site:services")), "has not published a verified public service list")
        for old_path in ("/book-appointment/", "/book-appointment.html", "/appointments/book-appointment/"):
            response = self.client.get(old_path + "?source=legacy")
            self.assertEqual(response.status_code, 301)
            self.assertEqual(response.url, "/request-appointment/?source=legacy")

    def test_anonymous_mobile_request_is_acknowledged_without_exposing_request_data(self):
        response = self.client.post(reverse("public_site:request_appointment"), self._request_data())
        self.assertRedirects(response, reverse("public_site:request_received"), fetch_redirect_response=False)
        appointment_request = AppointmentRequest.objects.get()
        self.assertEqual(appointment_request.phone, "+233247001122")
        self.assertEqual(appointment_request.status, AppointmentRequest.Status.NEW)
        self.assertTrue(SMSOutboxMessage.objects.filter(event_key=f"appointment-request-ack:{appointment_request.pk}").exists())
        self.assertTrue(SMSOutboxMessage.objects.filter(event_key=f"appointment-request-notice:{appointment_request.pk}").exists())
        acknowledgement = self.client.get(reverse("public_site:request_received"))
        self.assertContains(acknowledgement, "not a confirmed appointment")
        self.assertNotContains(acknowledgement, "Mabel Asante")
        self.assertNotContains(acknowledgement, appointment_request.phone)
        self.assertEqual(Appointment.objects.count(), 0)

    def test_public_request_queues_acknowledgement_and_configured_staff_notice_after_commit(self):
        MessagingSecuritySettings.objects.create(appointment_notification_phone="024 123 4567")
        with patch("clinic.sms.submit_sms_work") as submit, patch("clinic.sms.send_sms") as send, self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse("public_site:request_appointment"), self._request_data())
        self.assertRedirects(response, reverse("public_site:request_received"), fetch_redirect_response=False)
        appointment_request = AppointmentRequest.objects.get()
        acknowledgement = SMSOutboxMessage.objects.get(
            event=SMSOutboxMessage.Event.APPOINTMENT_REQUEST_ACK,
            appointment_request=appointment_request,
        )
        staff_notice = SMSOutboxMessage.objects.get(
            event=SMSOutboxMessage.Event.APPOINTMENT_REQUEST_NOTICE,
            appointment_request=appointment_request,
        )
        self.assertEqual(acknowledgement.status, SMSOutboxMessage.Status.QUEUED)
        self.assertEqual(acknowledgement.recipient, "+233247001122")
        self.assertIn("Reception will confirm your requested time", acknowledgement.message)
        self.assertNotIn("confirmed for", acknowledgement.message)
        self.assertEqual(staff_notice.status, SMSOutboxMessage.Status.QUEUED)
        self.assertEqual(staff_notice.recipient, "+233241234567")
        self.assertNotIn("Eye examination", staff_notice.message)
        self.assertNotIn("diagnos", staff_notice.message.lower())
        self.assertEqual(submit.call_count, 2)
        send.assert_not_called()

    def test_outbox_worker_dispatches_request_and_confirmation_messages_via_mock_provider(self):
        MessagingSecuritySettings.objects.create(appointment_notification_phone="0241234567")
        appointment_request = AppointmentRequest.objects.create(
            contact_name="Mabel Asante",
            phone="+233247001122",
            preferred_service="Eye examination",
            preferred_date=timezone.localdate() + timedelta(days=3),
            preferred_time="10:30",
        )
        appointment_request.refresh_from_db()
        patient = self.make_patient(phone="+233247001122", sms_opt_in=False)
        appointment = self.make_appointment(
            patient=patient,
            appointment_date=appointment_request.preferred_date,
            appointment_time="10:30",
            status=Appointment.Status.CONFIRMED,
        )
        appointment.refresh_from_db()
        with patch("clinic.sms.submit_sms_work"), patch("clinic.sms.send_sms", return_value=SMSResult("accepted", "arkesel", "accepted", "mock-reference")) as provider:
            acknowledgement, staff_notice = enqueue_appointment_request_messages(appointment_request)
            confirmation = enqueue_appointment_status_message(appointment, SMSOutboxMessage.Event.APPOINTMENT_CONFIRMED)
            for row in (acknowledgement, staff_notice, confirmation):
                self.assertEqual(process_outbox_message(row.pk), "accepted")
                row.refresh_from_db()
                self.assertEqual(row.status, SMSOutboxMessage.Status.ACCEPTED)

        self.assertEqual(provider.call_count, 3)
        self.assertEqual(provider.call_args_list[0].kwargs["recipient"], "+233247001122")
        self.assertIn("Reception will confirm your requested time", provider.call_args_list[0].kwargs["message"])
        self.assertNotIn("confirmed for", provider.call_args_list[0].kwargs["message"])
        self.assertEqual(provider.call_args_list[1].kwargs["recipient"], "+233241234567")
        self.assertNotIn("Eye examination", provider.call_args_list[1].kwargs["message"])
        confirmation_message = provider.call_args_list[2].kwargs["message"]
        self.assertIn("is confirmed for", confirmation_message)
        self.assertIn(appointment.appointment_date.strftime("%d %b %Y"), confirmation_message)
        self.assertIn(appointment.appointment_time.strftime("%H:%M"), confirmation_message)

    def test_public_appointment_form_is_rate_limited_by_ip(self):
        MessagingSecuritySettings.objects.create(public_form_max_submissions=3)
        url = reverse("public_site:request_appointment")
        for suffix in range(3):
            response = self.client.post(url, self._request_data(phone=f"02470011{suffix:02d}"))
            self.assertEqual(response.status_code, 302)
        blocked = self.client.post(url, self._request_data(phone="0247001199"))
        self.assertEqual(blocked.status_code, 429)
        self.assertContains(blocked, "Too many submissions", status_code=429)

    def test_request_inbox_is_available_to_reception_but_not_other_staff(self):
        anonymous = self.client.get(reverse("appointment:request_list"))
        self.assertEqual(anonymous.status_code, 302)
        self.client.force_login(self.accountant)
        denied = self.client.get(reverse("appointment:request_list"))
        self.assertEqual(denied.status_code, 403)
        self.client.force_login(self.receptionist)
        allowed = self.client.get(reverse("appointment:request_list"))
        self.assertEqual(allowed.status_code, 200)

    def test_returning_patient_request_converts_once_and_check_in_creates_one_visit(self):
        patient = self.make_patient(phone="+233247001122")
        appointment_request = AppointmentRequest.objects.create(**{
            **self._request_data(),
            "phone": "+233247001122",
            "preferred_date": timezone.localdate() + timedelta(days=3),
        })
        self.client.force_login(self.receptionist)
        match_url = reverse("appointment:request_match", args=[appointment_request.pk])
        self.client.post(match_url, {"patient": patient.pk})
        appointment_request.refresh_from_db()
        self.assertEqual(appointment_request.matched_patient, patient)
        self.assertEqual(appointment_request.patient_match, AppointmentRequest.PatientMatch.EXISTING)
        convert_url = reverse("appointment:request_convert", args=[appointment_request.pk])
        response = self.client.post(convert_url, self._schedule_data())
        self.assertEqual(response.status_code, 302)
        confirmation = SMSOutboxMessage.objects.get(patient=patient, event=SMSOutboxMessage.Event.APPOINTMENT_CONFIRMED)
        self.assertIn("appointment is confirmed", confirmation.message.lower())
        repeated = self.client.post(convert_url, self._schedule_data())
        self.assertEqual(repeated.status_code, 302)
        self.assertEqual(repeated.url, reverse("appointment:request_detail", args=[appointment_request.pk]))
        appointment_request.refresh_from_db()
        appointment = Appointment.objects.get(public_request=appointment_request)
        self.assertEqual(appointment.status, Appointment.Status.CONFIRMED)
        self.assertEqual(appointment.patient, patient)
        self.assertEqual(Appointment.objects.filter(public_request=appointment_request).count(), 1)
        self.assertEqual(appointment_request.status, AppointmentRequest.Status.CONVERTED)
        self.assertEqual(SMSOutboxMessage.objects.filter(event=SMSOutboxMessage.Event.APPOINTMENT_CONFIRMED, appointment=appointment).count(), 1)
        check_in = reverse("appointment:check_in", args=[appointment.pk])
        self.client.post(check_in)
        self.client.post(check_in)
        self.assertEqual(Visit.objects.filter(appointment=appointment).count(), 1)

    def test_confirmation_and_cancellation_queue_patient_messages_after_success(self):
        appointment = self.make_appointment()
        appointment.refresh_from_db()
        self.client.force_login(self.receptionist)
        with patch("clinic.sms.submit_sms_work") as submit:
            with self.captureOnCommitCallbacks(execute=True):
                confirmed = self.client.post(reverse("appointment:status", args=[appointment.pk]), {"status": Appointment.Status.CONFIRMED})
            self.assertEqual(confirmed.status_code, 302)
            confirmation = SMSOutboxMessage.objects.get(appointment=appointment, event=SMSOutboxMessage.Event.APPOINTMENT_CONFIRMED)
            self.assertEqual(confirmation.status, SMSOutboxMessage.Status.QUEUED)
            self.assertIn(appointment.appointment_date.strftime("%d %b %Y"), confirmation.message)
            self.assertIn(appointment.appointment_time.strftime("%H:%M"), confirmation.message)
            self.assertEqual(submit.call_count, 1)

            with self.captureOnCommitCallbacks(execute=True):
                cancelled = self.client.post(reverse("appointment:status", args=[appointment.pk]), {"status": Appointment.Status.CANCELLED})
            self.assertEqual(cancelled.status_code, 302)
            cancellation = SMSOutboxMessage.objects.get(appointment=appointment, event=SMSOutboxMessage.Event.APPOINTMENT_CANCELLED)
            self.assertIn("has been cancelled", cancellation.message)
            self.assertEqual(submit.call_count, 2)

            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(reverse("appointment:status", args=[appointment.pk]), {"status": Appointment.Status.CONFIRMED})
            self.assertEqual(SMSOutboxMessage.objects.filter(appointment=appointment).count(), 2)
            self.assertEqual(submit.call_count, 2)

    def test_public_request_then_patient_registration_queues_each_distinct_message_once(self):
        MessagingSecuritySettings.objects.create(appointment_notification_phone="0241234567")
        request_data = self._request_data(phone="0247001133", contact_name="New Patient", preferred_date=(timezone.localdate() + timedelta(days=4)).isoformat())
        with patch("clinic.sms.submit_sms_work") as request_submit, self.captureOnCommitCallbacks(execute=True):
            request_response = self.client.post(reverse("public_site:request_appointment"), request_data)
        self.assertRedirects(request_response, reverse("public_site:request_received"), fetch_redirect_response=False)
        self.assertEqual(request_submit.call_count, 2)
        appointment_request = AppointmentRequest.objects.get()
        self.client.force_login(self.receptionist)
        data = {
            "first_name": "New", "last_name": "Patient", "date_of_birth": "1992-06-12",
            "gender": "female", "phone": "0247001133", "email": "new@example.com",
            "alternative_phone": "", "national_id": "", "occupation": "", "address": "",
            "city": "", "region": "", "emergency_contact_name": "",
            "emergency_contact_relationship": "", "emergency_contact_phone": "",
            "sms_opt_in": "on", "registration_key": "42424242-2424-4242-8242-424242424242",
        }
        register_url = reverse("appointment:request_register_patient", args=[appointment_request.pk])
        with patch("clinic.sms.submit_sms_work") as submit, self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(register_url, data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(submit.call_count, 1)
        appointment_request.refresh_from_db()
        self.assertEqual(appointment_request.patient_match, AppointmentRequest.PatientMatch.REGISTERED)
        patient = appointment_request.matched_patient
        self.assertEqual(patient.registered_by, self.receptionist)
        outbox = SMSOutboxMessage.objects.get(patient=patient)
        self.assertEqual(outbox.status, SMSOutboxMessage.Status.QUEUED)
        self.assertEqual(outbox.recipient, "+233247001133")
        self.client.post(reverse("appointment:request_convert", args=[appointment_request.pk]), self._schedule_data(appointment_date=(timezone.localdate() + timedelta(days=4)).isoformat()))
        self.assertEqual(SMSOutboxMessage.objects.filter(patient=patient).count(), 2)
        self.assertEqual(SMSOutboxMessage.objects.get(patient=patient, event=SMSOutboxMessage.Event.PATIENT_WELCOME).message,
                         f"Welcome to Eye Solutions. Your patient number is {patient.patient_number}. For appointments, call 030 266 4363 or 0550719972.")
        self.assertEqual(SMSOutboxMessage.objects.filter(appointment_request=appointment_request).count(), 2)
        self.assertEqual(SMSOutboxMessage.objects.filter(appointment_request=appointment_request, event=SMSOutboxMessage.Event.APPOINTMENT_REQUEST_ACK).count(), 1)
        self.assertEqual(SMSOutboxMessage.objects.filter(appointment_request=appointment_request, event=SMSOutboxMessage.Event.APPOINTMENT_REQUEST_NOTICE).count(), 1)
        self.assertEqual(SMSOutboxMessage.objects.filter(appointment=Appointment.objects.get(public_request=appointment_request), event=SMSOutboxMessage.Event.APPOINTMENT_CONFIRMED).count(), 1)
        self.assertEqual(SMSOutboxMessage.objects.filter(appointment_request=appointment_request).values("event_key").distinct().count(), 2)
        self.assertEqual(Appointment.objects.filter(public_request=appointment_request, patient=patient).count(), 1)

    def test_slot_conflict_keeps_request_available_for_another_time(self):
        requested_date = timezone.localdate() + timedelta(days=5)
        patient = self.make_patient(phone="+233247001122")
        other = self.make_patient(first_name="Kwame", phone="+233247001123")
        self.make_appointment(patient=other, appointment_date=requested_date, appointment_time="10:30", practitioner=self.clinician)
        appointment_request = AppointmentRequest.objects.create(**{
            **self._request_data(), "phone": "+233247001122", "preferred_date": requested_date,
        }, matched_patient=patient, patient_match=AppointmentRequest.PatientMatch.EXISTING, status=AppointmentRequest.Status.MATCHED)
        self.client.force_login(self.receptionist)
        url = reverse("appointment:request_convert", args=[appointment_request.pk])
        conflict = self.client.post(url, self._schedule_data(appointment_date=requested_date.isoformat()))
        self.assertEqual(conflict.status_code, 200)
        self.assertContains(conflict, "already has an appointment")
        appointment_request.refresh_from_db()
        self.assertEqual(appointment_request.status, AppointmentRequest.Status.MATCHED)
        self.assertEqual(Appointment.objects.filter(public_request=appointment_request).count(), 0)
        response = self.client.post(url, self._schedule_data(appointment_date=requested_date.isoformat(), appointment_time="11:00"))
        self.assertEqual(response.status_code, 302)
        appointment_request.refresh_from_db()
        self.assertEqual(appointment_request.status, AppointmentRequest.Status.CONVERTED)
        self.assertEqual(Appointment.objects.filter(public_request=appointment_request).count(), 1)

    def test_shared_phone_prompts_reception_to_review_records(self):
        self.make_patient(phone="+233247001122")
        self.make_patient(first_name="Abena", phone="+233247001122")
        appointment_request = AppointmentRequest.objects.create(**{
            **self._request_data(), "phone": "+233247001122",
            "preferred_date": timezone.localdate() + timedelta(days=3),
        })
        self.client.force_login(self.receptionist)
        response = self.client.get(reverse("appointment:request_detail", args=[appointment_request.pk]))
        self.assertContains(response, "Shared phone number")
        self.assertContains(response, "Confirm the visitor’s identity")
