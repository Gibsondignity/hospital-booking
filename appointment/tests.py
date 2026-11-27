from datetime import timedelta
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from clinic.test_helpers import ClinicTestCase
from clinic.models import SMSOutboxMessage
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
        self.assertContains(home, "Accra Eye Clinic")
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
        acknowledgement = self.client.get(reverse("public_site:request_received"))
        self.assertContains(acknowledgement, "not a confirmed appointment")
        self.assertNotContains(acknowledgement, "Mabel Asante")
        self.assertNotContains(acknowledgement, appointment_request.phone)
        self.assertEqual(Appointment.objects.count(), 0)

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
        self.assertFalse(SMSOutboxMessage.objects.filter(patient=patient).exists())
        repeated = self.client.post(convert_url, self._schedule_data())
        self.assertEqual(repeated.status_code, 302)
        self.assertEqual(repeated.url, reverse("appointment:request_detail", args=[appointment_request.pk]))
        appointment_request.refresh_from_db()
        appointment = Appointment.objects.get(public_request=appointment_request)
        self.assertEqual(appointment.patient, patient)
        self.assertEqual(Appointment.objects.filter(public_request=appointment_request).count(), 1)
        self.assertEqual(appointment_request.status, AppointmentRequest.Status.CONVERTED)
        check_in = reverse("appointment:check_in", args=[appointment.pk])
        self.client.post(check_in)
        self.client.post(check_in)
        self.assertEqual(Visit.objects.filter(appointment=appointment).count(), 1)

    def test_new_patient_registration_is_the_only_public_request_sms_trigger(self):
        appointment_request = AppointmentRequest.objects.create(**{
            **self._request_data(phone="0247001133", contact_name="New Patient"),
            "preferred_date": timezone.localdate() + timedelta(days=4),
        })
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
        self.assertEqual(SMSOutboxMessage.objects.filter(patient=patient).count(), 1)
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
