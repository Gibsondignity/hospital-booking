from django.urls import reverse

from appointment.models import Appointment
from clinic.test_helpers import ClinicTestCase
from clinical.models import Diagnosis, ExaminationDiagnosis
from clinical.services import finalize_examination

from .models import Visit


class VisitTests(ClinicTestCase):
    def test_walk_in_form_uses_sectioned_layout(self):
        self.client.force_login(self.receptionist)
        response = self.client.get(reverse("visits:walk_in"))
        self.assertContains(response, "Patient and practitioner")
        self.assertContains(response, "Visit information")
        self.assertContains(response, 'class="panel form-card"', html=False)

    def test_visit_and_queue_tables_use_shared_data_table(self):
        self.client.force_login(self.receptionist)
        self.assertContains(self.client.get(reverse("visits:list")), 'class="data-table"', html=False)
        self.assertContains(self.client.get(reverse("visits:queue")), 'class="data-table"', html=False)

    def test_walk_in_visit_does_not_require_appointment(self):
        patient = self.make_patient()
        self.client.force_login(self.receptionist)
        response = self.client.post(reverse("visits:walk_in"), {"patient": patient.pk, "practitioner": self.clinician.pk, "chief_complaint": "Eye pain", "notes": ""})
        self.assertEqual(response.status_code, 302)
        visit = Visit.objects.get(patient=patient)
        self.assertEqual(visit.visit_type, Visit.VisitType.WALK_IN)
        self.assertIsNone(visit.appointment)

    def test_walk_in_form_opens_in_modal_with_preselected_patient_context(self):
        patient = self.make_patient()
        self.client.force_login(self.receptionist)
        response = self.client.get(reverse("visits:walk_in"), {"patient": patient.pk}, headers={"HX-Request": "true"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-modal-form')
        self.assertContains(response, f'value="{patient.full_name} · {patient.patient_number}"')

        response = self.client.post(reverse("visits:walk_in"), {"patient": patient.pk, "patient_search": patient.full_name, "practitioner": self.clinician.pk, "chief_complaint": "Routine review", "notes": ""}, headers={"HX-Request": "true"})
        self.assertEqual(response.status_code, 204)
        visit = Visit.objects.get(patient=patient)
        self.assertEqual(visit.visit_type, Visit.VisitType.WALK_IN)

    def test_waiting_queue_shows_checked_in_patient(self):
        appointment = self.make_appointment()
        self.client.force_login(self.receptionist)
        self.client.post(reverse("appointment:check_in", args=[appointment.pk]))
        response = self.client.get(reverse("visits:queue"))
        self.assertContains(response, appointment.patient.full_name)

    def test_clinician_can_start_and_complete_consultation(self):
        appointment = self.make_appointment()
        visit = Visit.objects.create(patient=appointment.patient, appointment=appointment, practitioner=self.clinician, created_by=self.receptionist)
        self.client.force_login(self.clinician)
        self.client.post(reverse("visits:status", args=[visit.pk]), {"status": "in_consultation"})
        visit.refresh_from_db()
        appointment.refresh_from_db()
        self.assertEqual(visit.status, Visit.Status.IN_CONSULTATION)
        self.assertEqual(appointment.status, Appointment.Status.IN_CONSULTATION)
        self.assertIsNotNone(visit.consultation_started_at)
        examination = visit.clinical_examination
        examination.chief_complaint = "Routine examination"
        examination.save()
        diagnosis = Diagnosis.objects.create(name="Routine eye examination")
        ExaminationDiagnosis.objects.create(examination=examination, diagnosis=diagnosis, is_primary=True, created_by=self.clinician)
        finalize_examination(examination, self.clinician)
        self.client.post(reverse("visits:status", args=[visit.pk]), {"status": "completed"})
        visit.refresh_from_db()
        appointment.refresh_from_db()
        self.assertEqual(visit.status, Visit.Status.COMPLETED)
        self.assertEqual(appointment.status, Appointment.Status.COMPLETED)
        self.assertIsNotNone(visit.consultation_ended_at)

    def test_receptionist_cannot_modify_clinical_visit_status(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        self.client.force_login(self.receptionist)
        self.assertEqual(self.client.post(reverse("visits:status", args=[visit.pk]), {"status": "in_consultation"}).status_code, 403)

    def test_invalid_visit_transition_is_rejected(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        self.client.force_login(self.clinician)
        self.client.post(reverse("visits:status", args=[visit.pk]), {"status": "completed"})
        visit.refresh_from_db()
        self.assertEqual(visit.status, Visit.Status.WAITING)
