from datetime import timedelta
from html.parser import HTMLParser

from django.urls import reverse
from django.utils import timezone
from django.db import connection
from django.test.utils import CaptureQueriesContext

from clinic.test_helpers import ClinicTestCase
from appointment.models import Appointment
from clinical.models import ClinicalExamination, EyeglassPrescription, FollowUpRecommendation
from visits.models import Visit
from clinic.models import AuditLog, MessagingSecuritySettings


class AppShellParser(HTMLParser):
    """Collect the app shell's direct element children in rendered order."""

    void_elements = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self):
        super().__init__()
        self.in_shell = False
        self.shell_depth = 0
        self.children = []

    def handle_starttag(self, tag, attrs):
        classes = dict(attrs).get("class", "").split()
        if not self.in_shell and "app-shell" in classes:
            self.in_shell = True
            return
        if not self.in_shell:
            return
        if self.shell_depth == 0:
            self.children.append((tag, classes))
        if tag not in self.void_elements:
            self.shell_depth += 1

    def handle_endtag(self, tag):
        if not self.in_shell:
            return
        if self.shell_depth == 0 and tag == "div":
            self.in_shell = False
            return
        self.shell_depth -= 1


class DashboardTests(ClinicTestCase):
    def test_dashboard_requires_login(self):
        response = self.client.get(reverse("dashboard:home"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("accounts:login"), response.url)

    def test_app_shell_contains_only_sidebar_then_main(self):
        self.client.force_login(self.receptionist)
        response = self.client.get(reverse("dashboard:home"))
        parser = AppShellParser()
        parser.feed(response.content.decode())
        self.assertEqual(parser.children, [("aside", ["sidebar"]), ("main", ["main-content"])])

    def test_dashboard_shows_real_patient_metrics(self):
        patient = self.make_patient()
        Visit.objects.create(patient=patient, created_by=self.receptionist)
        self.client.force_login(self.receptionist)
        response = self.client.get(reverse("dashboard:home"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["metrics"]["active_patients"], 1)
        self.assertEqual(response.context["metrics"]["waiting_patients"], 1)

    def test_dashboard_does_not_show_fake_financial_metrics(self):
        self.client.force_login(self.receptionist)
        response = self.client.get(reverse("dashboard:home"))
        self.assertNotContains(response, "Today's revenue")

    def test_navigation_hides_staff_management_from_receptionist(self):
        self.client.force_login(self.receptionist)
        response = self.client.get(reverse("dashboard:home"))
        self.assertNotContains(response, reverse("accounts:staff_list"))

    def test_today_activity_counts_use_correct_status_and_dates(self):
        today = timezone.localdate()
        patient = self.make_patient()
        self.make_appointment(patient=patient, appointment_date=today, status=Appointment.Status.COMPLETED)
        self.make_appointment(patient=patient, appointment_date=today, appointment_time="10:00", status=Appointment.Status.SCHEDULED)
        self.make_appointment(patient=patient, appointment_date=today + timedelta(days=1), appointment_time="11:00")
        Visit.objects.create(patient=patient, practitioner=self.clinician, created_by=self.receptionist, status=Visit.Status.WAITING)
        Visit.objects.create(patient=patient, practitioner=self.clinician, created_by=self.receptionist, status=Visit.Status.IN_CONSULTATION)
        Visit.objects.create(patient=patient, practitioner=self.clinician, created_by=self.receptionist, status=Visit.Status.COMPLETED, consultation_ended_at=timezone.now())
        self.client.force_login(self.receptionist)
        metrics = self.client.get(reverse("dashboard:home")).context["metrics"]
        self.assertEqual(metrics["today_appointments"], 2)
        self.assertEqual(metrics["appointments_completed"], 1)
        self.assertEqual(metrics["appointments_remaining"], 1)
        self.assertEqual(metrics["waiting_patients"], 1)
        self.assertEqual(metrics["in_consultation"], 1)
        self.assertEqual(metrics["completed_today"], 1)

    def test_new_patient_counts_are_real(self):
        self.make_patient()
        self.client.force_login(self.receptionist)
        metrics = self.client.get(reverse("dashboard:home")).context["metrics"]
        self.assertEqual(metrics["new_patients_today"], 1)
        self.assertEqual(metrics["new_patients_this_month"], 1)

    def test_follow_up_and_prescription_counts_for_clinician(self):
        today = timezone.localdate()
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, practitioner=self.clinician, created_by=self.receptionist)
        examination = ClinicalExamination.objects.create(patient=patient, visit=visit, practitioner=self.clinician, created_by=self.clinician)
        FollowUpRecommendation.objects.create(examination=examination, patient=patient, required=True, due_date=today + timedelta(days=3))
        EyeglassPrescription.objects.create(patient=patient, visit=visit, examination=examination, prescriber=self.clinician, status=EyeglassPrescription.Status.ACTIVE, valid_until=today + timedelta(days=20), od_sphere=0)
        self.client.force_login(self.clinician)
        metrics = self.client.get(reverse("dashboard:home")).context["metrics"]
        self.assertEqual(metrics["follow_ups_due_soon"], 1)
        self.assertEqual(metrics["prescriptions_expiring"], 1)

    def test_receptionist_does_not_receive_clinical_data(self):
        self.client.force_login(self.receptionist)
        response = self.client.get(reverse("dashboard:home"))
        self.assertFalse(response.context["can_view_clinical"])
        self.assertEqual(list(response.context["follow_ups"]), [])
        self.assertNotContains(response, "Upcoming follow-ups")

    def test_accountant_does_not_receive_clinical_data(self):
        self.client.force_login(self.accountant)
        response = self.client.get(reverse("dashboard:home"))
        self.assertFalse(response.context["can_view_clinical"])
        self.assertFalse(response.context["can_view_prescriptions"])
        self.assertEqual(list(response.context["follow_ups"]), [])

    def test_practitioner_metrics_are_scoped_to_assigned_work(self):
        today = timezone.localdate()
        patient = self.make_patient()
        self.make_appointment(patient=patient, appointment_date=today, practitioner=self.clinician)
        self.make_appointment(patient=patient, appointment_date=today, appointment_time="10:00", practitioner=None)
        self.client.force_login(self.clinician)
        response = self.client.get(reverse("dashboard:home"))
        self.assertEqual(response.context["metrics"]["today_appointments"], 1)

    def test_chart_period_has_correct_day_range_and_counts(self):
        today = timezone.localdate()
        patient = self.make_patient()
        self.make_appointment(patient=patient, appointment_date=today)
        self.client.force_login(self.receptionist)
        chart = self.client.get(reverse("dashboard:home") + "?period=7d").context["trend_chart"]
        self.assertEqual(len(chart["labels"]), 7)
        self.assertEqual(chart["appointments"][-1], 1)

    def test_invalid_chart_period_falls_back_to_seven_days(self):
        self.client.force_login(self.receptionist)
        response = self.client.get(reverse("dashboard:home") + "?period=invalid")
        self.assertEqual(response.context["period"], "7d")
        self.assertEqual(len(response.context["trend_chart"]["labels"]), 7)

    def test_empty_states_render(self):
        self.client.force_login(self.receptionist)
        response = self.client.get(reverse("dashboard:home"))
        self.assertContains(response, "Clinic overview")
        self.assertContains(response, "No completed visits in the last 30 days")
        self.assertContains(response, "No appointments in the last 30 days")
        self.assertNotContains(response, "Register patient")
        self.assertNotContains(response, "Check in")

    def test_read_only_overview_and_optical_renewal_summary(self):
        from datetime import date
        from optical.models import CollectionRecord, CollectionRecordLine, Frame, FrameCategory, LensProduct, OpticalOrder, OpticalOrderItem

        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, practitioner=self.clinician, created_by=self.receptionist)
        exam = ClinicalExamination.objects.create(patient=patient, visit=visit, practitioner=self.clinician, created_by=self.clinician)
        rx = EyeglassPrescription.objects.create(patient=patient, visit=visit, examination=exam, prescriber=self.clinician, status=EyeglassPrescription.Status.ACTIVE, od_sphere=0)
        exam.status = ClinicalExamination.Status.FINALIZED
        exam.finalized_at = timezone.now()
        exam.finalized_by = self.clinician
        exam.save()
        issue = rx.issues.create(version=1, snapshot={"values": {}}, issued_by=self.clinician)
        cat = FrameCategory.objects.create(name="Full Rim")
        frame = Frame.objects.create(sku="FR-1", name="Classic", brand="Test", category=cat, selling_price="100.00", quantity_in_stock=5)
        lens = LensProduct.objects.create(code="LN-1", name="Single", selling_price="50.00")
        order = OpticalOrder.objects.create(patient=patient, prescription=rx, prescription_issue=issue, visit=visit, prescribing_practitioner=self.clinician, status=OpticalOrder.Status.READY, created_by=self.administrator, updated_by=self.administrator)
        item = OpticalOrderItem.objects.create(order=order, frame=frame, lens_product=lens, quantity=1)
        due_soon = timezone.localdate() + timedelta(days=10)
        collected_at = timezone.make_aware(timezone.datetime.combine(due_soon.replace(year=due_soon.year - 2), timezone.datetime.min.time()))
        record = CollectionRecord.objects.create(order=order, patient=patient, prescription_issue=issue, collected_at=collected_at, handed_over_by=self.administrator)
        CollectionRecordLine.objects.create(collection_record=record, order_item=item, quantity=1, remaining_quantity=1, pair_label="Pair 1", renewal_due_date=due_soon)

        self.client.force_login(self.administrator)
        response = self.client.get(reverse("dashboard:home"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["metrics"]["glasses_ready"], 1)
        self.assertEqual(response.context["metrics"]["renewals_due_30d"], 1)
        self.assertContains(response, "Glasses ready for collection")
        self.assertContains(response, "Renewals due in the next 30 days")

    def test_dashboard_query_count_stays_bounded(self):
        self.make_patient()
        self.client.force_login(self.administrator)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse("dashboard:home"))
        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(queries), 32)

    def test_messaging_security_settings_are_administrator_only(self):
        url = reverse("dashboard:messaging_security_settings")
        self.client.force_login(self.receptionist)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.accountant)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.administrator)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Messaging &amp; Security")
        self.assertContains(response, "Unconfigured")
        edit = self.client.get(reverse("dashboard:messaging_security_settings_edit"), headers={"HX-Request": "true"})
        self.assertContains(edit, "data-modal-form")
        self.assertContains(edit, "Failed login attempts")

    def test_messaging_settings_normalize_and_audit_destination_and_safe_limits(self):
        self.client.force_login(self.administrator)
        url = reverse("dashboard:messaging_security_settings_edit")
        valid_data = {
            "appointment_notification_phone": "024 123 4567",
            "login_max_attempts": "6",
            "login_window_minutes": "20",
            "login_cooldown_minutes": "30",
            "public_form_max_submissions": "8",
            "public_form_window_minutes": "15",
            "public_form_cooldown_minutes": "45",
        }
        invalid = self.client.post(url, {**valid_data, "appointment_notification_phone": "not a Ghana number"}, headers={"HX-Request": "true"})
        self.assertEqual(invalid.status_code, 200)
        self.assertContains(invalid, "valid Ghana number")
        self.assertIsNone(MessagingSecuritySettings.current().updated_by)

        saved = self.client.post(url, valid_data, headers={"HX-Request": "true"})
        self.assertEqual(saved.status_code, 204)
        self.assertEqual(saved.headers["HX-Trigger"], "clinic-modal-saved")
        config = MessagingSecuritySettings.current()
        self.assertEqual(config.appointment_notification_phone, "+233241234567")
        self.assertEqual(config.login_max_attempts, 6)
        self.assertEqual(config.public_form_cooldown_minutes, 45)
        self.assertEqual(config.updated_by, self.administrator)
        audit = AuditLog.objects.get(action="messaging_security.settings_updated", actor=self.administrator)
        self.assertIn("appointment_notification_phone", audit.metadata["changed_fields"])
        self.assertIsNotNone(audit.timestamp)

        disabled = self.client.post(url, {**valid_data, "login_max_attempts": "0"}, headers={"HX-Request": "true"})
        self.assertEqual(disabled.status_code, 200)
        self.assertContains(disabled, "Ensure this value is greater than or equal to 3")
        config.refresh_from_db()
        self.assertEqual(config.login_max_attempts, 6)
