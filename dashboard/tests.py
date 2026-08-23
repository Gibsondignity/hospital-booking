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
        self.assertContains(response, "There are no appointments scheduled for today.")
        self.assertContains(response, "The waiting queue is currently clear.")

    def test_administrator_sees_workload_and_activity(self):
        from clinic.models import AuditLog

        AuditLog.objects.create(actor=self.receptionist, action="patient.created", resource_type="patients.patient", resource_id="1")
        self.client.force_login(self.administrator)
        response = self.client.get(reverse("dashboard:home"))
        self.assertGreaterEqual(len(response.context["workload"]), 1)
        self.assertEqual(len(response.context["recent_activity"]), 1)
        self.assertContains(response, "Practitioner workload today")

    def test_dashboard_query_count_stays_bounded(self):
        self.make_patient()
        self.client.force_login(self.administrator)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse("dashboard:home"))
        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(queries), 32)
