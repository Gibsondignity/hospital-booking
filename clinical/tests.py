"""Dedicated clinical workflow tests."""

from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffRole
from clinic.test_helpers import ClinicTestCase
from clinical.models import (
    ClinicalExamination,
    Diagnosis,
    EyeglassPrescription,
    ExaminationDiagnosis,
    FollowUpRecommendation,
    Refraction,
    VisualAcuity,
)
from clinical.services import (
    amend_finalized_examination,
    complete_visit,
    finalize_examination,
    finalize_prescription,
    get_or_create_related,
    get_previous_prescription,
    prepare_preconsultation,
    start_consultation,
)
from visits.models import Visit


def add_primary_diagnosis(exam, user, name="Comprehensive eye examination"):
    diagnosis, _ = Diagnosis.objects.get_or_create(name=name)
    return ExaminationDiagnosis.objects.create(
        examination=exam,
        diagnosis=diagnosis,
        is_primary=True,
        created_by=user,
    )


class ConsultationWorkflowTests(ClinicTestCase):
    def test_consultation_sections_are_readable_and_edit_as_modal_fragments(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        exam.chief_complaint = "Blurred vision"
        exam.save()
        self.client.force_login(self.clinician)

        page = self.client.get(reverse("clinical:consultation", args=[visit.pk]))
        self.assertContains(page, "Blurred vision")
        self.assertContains(page, "Edit complaint")
        self.assertNotContains(page, 'name="chief_complaint"')

        modal = self.client.get(
            reverse("clinical:consultation", args=[visit.pk]) + "?edit=history",
            HTTP_HX_REQUEST="true",
        )
        self.assertContains(modal, 'class="modal-panel"')
        self.assertContains(modal, 'name="chief_complaint"')
        self.assertContains(modal, "Edit complaint")

    def test_clinical_modal_validation_and_save_responses(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        start_consultation(visit, self.clinician)
        self.client.force_login(self.clinician)
        url = reverse("clinical:consultation", args=[visit.pk]) + "?edit=history"
        invalid = self.client.post(
            url,
            {"section": "history", "chief_complaint": "Blurred vision", "affected_eye": "invalid"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(invalid.status_code, 200)
        self.assertContains(invalid, 'class="modal-panel"')
        self.assertContains(invalid, "Please correct the following")

        saved = self.client.post(
            url,
            {
                "section": "history", "chief_complaint": "Blurred vision", "complaint_duration": "2 days",
                "affected_eye": "both", "presenting_history": "Gradual onset", "previous_spectacle_use": "Yes",
                "contact_lens_use": "No", "previous_eye_condition": "", "previous_eye_surgery": "",
                "previous_eye_trauma": "", "current_eye_medication": "", "general_medication": "",
                "systemic_illness": "", "family_ocular_history": "", "additional_history": "",
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(saved.status_code, 204)
        self.assertEqual(saved.headers["HX-Trigger"], "clinic-modal-saved")

    def test_staff_without_clinical_access_cannot_fetch_section_modal(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        start_consultation(visit, self.clinician)
        self.client.force_login(self.receptionist)
        response = self.client.get(
            reverse("clinical:consultation", args=[visit.pk]) + "?edit=history",
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(response.status_code, 403)

    def test_optometrist_can_start_consultation(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        self.client.force_login(self.clinician)
        response = self.client.post(reverse("clinical:consultation_start", args=[visit.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(ClinicalExamination.objects.filter(visit=visit).exists())
        visit.refresh_from_db()
        self.assertEqual(visit.status, Visit.Status.IN_CONSULTATION)

    def test_unauthorized_user_cannot_start_consultation(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        self.client.force_login(self.receptionist)
        response = self.client.post(reverse("clinical:consultation_start", args=[visit.pk]))
        self.assertEqual(response.status_code, 403)

    def test_continue_consultation_does_not_duplicate_examination(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        start_consultation(visit, self.clinician)
        self.client.force_login(self.clinician)
        self.client.post(reverse("clinical:consultation_start", args=[visit.pk]))
        self.assertEqual(ClinicalExamination.objects.filter(visit=visit).count(), 1)

    def test_walk_in_consultation_works(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, visit_type=Visit.VisitType.WALK_IN, created_by=self.receptionist)
        self.client.force_login(self.clinician)
        response = self.client.post(reverse("clinical:consultation_start", args=[visit.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(ClinicalExamination.objects.filter(visit=visit).count(), 1)


class ClinicalExaminationTests(ClinicTestCase):
    def test_examination_linked_to_correct_visit_and_patient(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        self.assertEqual(exam.patient, patient)
        self.assertEqual(exam.visit, visit)

    def test_draft_save_preserves_data(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        exam.chief_complaint = "Blurred vision"
        exam.save()
        self.assertEqual(ClinicalExamination.objects.get(pk=exam.pk).chief_complaint, "Blurred vision")

    def test_valid_history_data_saves(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        self.client.force_login(self.clinician)
        response = self.client.post(
            reverse("clinical:consultation", args=[visit.pk]),
            {"section": "history", "chief_complaint": "Blurred vision", "complaint_duration": "2 days", "affected_eye": "both", "presenting_history": "Gradual onset", "previous_spectacle_use": "Yes", "contact_lens_use": "No", "previous_eye_condition": "", "previous_eye_surgery": "", "previous_eye_trauma": "", "current_eye_medication": "", "general_medication": "", "systemic_illness": "", "family_ocular_history": "", "additional_history": ""},
        )
        self.assertEqual(response.status_code, 302)
        exam.refresh_from_db()
        self.assertEqual(exam.chief_complaint, "Blurred vision")

    def test_finalization_works(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        exam.chief_complaint = "Headache"
        exam.save()
        add_primary_diagnosis(exam, self.clinician)
        finalize_examination(exam, self.clinician)
        exam.refresh_from_db()
        self.assertEqual(exam.status, ClinicalExamination.Status.FINALIZED)
        self.assertIsNotNone(exam.finalized_at)

    def test_finalized_examination_becomes_protected(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        exam.chief_complaint = "Headache"
        exam.save()
        add_primary_diagnosis(exam, self.clinician)
        finalize_examination(exam, self.clinician)
        exam.chief_complaint = "Changed"
        with self.assertRaises(Exception):
            exam.save()

    def test_unauthorized_amendment_rejected(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        exam.chief_complaint = "Headache"
        exam.save()
        add_primary_diagnosis(exam, self.clinician)
        finalize_examination(exam, self.clinician)
        with self.assertRaises(Exception):
            amend_finalized_examination(exam, self.receptionist)


class VisualAcuityTests(ClinicTestCase):
    def test_od_values_save_correctly(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        related = get_or_create_related(exam)
        va = related["visual_acuity"]
        va.od_distance_unaided = "6/6"
        va.os_distance_unaided = "6/9"
        va.save()
        self.assertEqual(VisualAcuity.objects.get(pk=va.pk).od_distance_unaided, "6/6")
        self.assertEqual(VisualAcuity.objects.get(pk=va.pk).os_distance_unaided, "6/9")

    def test_clinical_notation_accepted(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        related = get_or_create_related(exam)
        va = related["visual_acuity"]
        va.od_distance_unaided = "CF"
        va.save()
        self.assertEqual(VisualAcuity.objects.get(pk=va.pk).od_distance_unaided, "CF")


class RefractionTests(ClinicTestCase):
    def setUp(self):
        super().setUp()
        self.exam = start_consultation(Visit.objects.create(patient=self.make_patient(), created_by=self.receptionist), self.clinician)
        get_or_create_related(self.exam)
        self.refraction = self.exam.refractions.get(stage=Refraction.Stage.SUBJECTIVE)

    def test_positive_sphere(self):
        self.refraction.od_sphere = 1.50
        self.refraction.os_sphere = 2.00
        self.refraction.save()
        self.assertEqual(Refraction.objects.get(pk=self.refraction.pk).od_sphere, 1.50)

    def test_negative_sphere(self):
        self.refraction.od_sphere = -3.25
        self.refraction.os_sphere = -1.75
        self.refraction.save()
        self.assertEqual(Refraction.objects.get(pk=self.refraction.pk).od_sphere, -3.25)

    def test_axis_minimum_maximum(self):
        self.refraction.od_axis = 0
        self.refraction.os_axis = 180
        self.refraction.save()
        self.assertEqual(Refraction.objects.get(pk=self.refraction.pk).od_axis, 0)
        self.assertEqual(Refraction.objects.get(pk=self.refraction.pk).os_axis, 180)

    def test_invalid_axis_rejected(self):
        self.refraction.od_axis = 181
        with self.assertRaises(Exception):
            self.refraction.full_clean()

    def test_od_os_values_remain_separate(self):
        self.refraction.od_sphere = -2.00
        self.refraction.os_sphere = -1.00
        self.refraction.save()
        self.assertEqual(Refraction.objects.get(pk=self.refraction.pk).od_sphere, -2.00)
        self.assertEqual(Refraction.objects.get(pk=self.refraction.pk).os_sphere, -1.00)


class IOPTests(ClinicTestCase):
    def test_valid_pressure_saves(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        related = get_or_create_related(exam)
        measurements = related["measurements"]
        measurements.od_iop = 15
        measurements.os_iop = 14
        measurements.save()
        self.assertEqual(measurements.od_iop, 15)

    def test_negative_pressure_rejected(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        related = get_or_create_related(exam)
        measurements = related["measurements"]
        measurements.od_iop = -1
        with self.assertRaises(Exception):
            measurements.full_clean()


class DiagnosisTests(ClinicTestCase):
    def setUp(self):
        super().setUp()
        self.diagnosis = Diagnosis.objects.create(name="Myopia", is_active=True)

    def test_primary_diagnosis(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        ExaminationDiagnosis.objects.create(examination=exam, diagnosis=self.diagnosis, is_primary=True, created_by=self.clinician)
        self.assertTrue(ExaminationDiagnosis.objects.filter(examination=exam, is_primary=True).exists())

    def test_single_primary_diagnosis_constraint(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        ExaminationDiagnosis.objects.create(examination=exam, diagnosis=self.diagnosis, is_primary=True, created_by=self.clinician)
        second_diagnosis = Diagnosis.objects.create(name="Hyperopia", is_active=True)
        with self.assertRaises(Exception):
            ExaminationDiagnosis.objects.create(examination=exam, diagnosis=second_diagnosis, is_primary=True, created_by=self.clinician)


class PrescriptionTests(ClinicTestCase):
    def test_prescription_creation(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        prescription = EyeglassPrescription.objects.create(
            examination=exam,
            patient=patient,
            visit=visit,
            prescriber=self.clinician,
            od_sphere=-2.00,
            os_sphere=-1.00,
        )
        self.assertEqual(prescription.od_sphere, -2.00)
        self.assertEqual(prescription.os_sphere, -1.00)

    def test_default_expiry_calculation(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        prescription = EyeglassPrescription.objects.create(
            examination=exam,
            patient=patient,
            visit=visit,
            prescriber=self.clinician,
            issue_date=date.today(),
            od_sphere=0,
        )
        expected = date.today() + timedelta(days=365)
        self.assertEqual(prescription.valid_until, expected)

    def test_manual_expiry_override(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        prescription = EyeglassPrescription.objects.create(
            examination=exam,
            patient=patient,
            visit=visit,
            prescriber=self.clinician,
            issue_date=date.today(),
            valid_until=date.today() + timedelta(days=180),
            od_sphere=0,
        )
        self.assertEqual(prescription.valid_until, date.today() + timedelta(days=180))

    def test_expiry_before_issue_rejected(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        prescription = EyeglassPrescription(
            examination=exam,
            patient=patient,
            visit=visit,
            prescriber=self.clinician,
            issue_date=date.today(),
            valid_until=date.today() - timedelta(days=1),
        )
        with self.assertRaises(Exception):
            prescription.full_clean()

    def test_previous_prescription_retrieval(self):
        patient = self.make_patient()
        visit1 = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam1 = start_consultation(visit1, self.clinician)
        old_prescription = EyeglassPrescription.objects.create(
            examination=exam1,
            patient=patient,
            visit=visit1,
            prescriber=self.clinician,
            status=EyeglassPrescription.Status.ACTIVE,
            issue_date=date.today() - timedelta(days=30),
            od_sphere=0,
        )
        visit2 = Visit.objects.create(patient=patient, created_by=self.receptionist)
        new_exam = ClinicalExamination.objects.create(patient=patient, visit=visit2, practitioner=self.clinician, created_by=self.clinician)
        previous = get_previous_prescription(patient, new_exam)
        self.assertEqual(previous, old_prescription)

    def test_expiring_soon_queryset(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        EyeglassPrescription.objects.create(
            examination=exam,
            patient=patient,
            visit=visit,
            prescriber=self.clinician,
            status=EyeglassPrescription.Status.ACTIVE,
            issue_date=date.today() - timedelta(days=300),
            valid_until=date.today() + timedelta(days=5),
            od_sphere=0,
        )
        qs = EyeglassPrescription.objects.expiring_soon(days=30)
        self.assertEqual(qs.count(), 1)

    def test_expired_queryset(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        EyeglassPrescription.objects.create(
            examination=exam,
            patient=patient,
            visit=visit,
            prescriber=self.clinician,
            status=EyeglassPrescription.Status.ACTIVE,
            issue_date=date.today() - timedelta(days=400),
            valid_until=date.today() - timedelta(days=1),
            od_sphere=0,
        )
        qs = EyeglassPrescription.objects.expired()
        self.assertEqual(qs.count(), 1)


class FollowUpTests(ClinicTestCase):
    def test_valid_follow_up(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        follow_up = FollowUpRecommendation.objects.create(
            examination=exam,
            patient=patient,
            required=True,
            due_date=date.today() + timedelta(days=30),
            reason="Routine check",
        )
        self.assertEqual(follow_up.due_date, date.today() + timedelta(days=30))

    def test_past_follow_up_date_rejected(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        follow_up = FollowUpRecommendation(
            examination=exam,
            patient=patient,
            required=True,
            due_date=date.today() - timedelta(days=1),
            reason="Routine check",
        )
        with self.assertRaises(Exception):
            follow_up.full_clean()

    def test_due_soon_query(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        FollowUpRecommendation.objects.create(
            examination=exam,
            patient=patient,
            required=True,
            due_date=date.today() + timedelta(days=5),
        )
        qs = FollowUpRecommendation.objects.upcoming(days=30)
        self.assertEqual(qs.count(), 1)

    def test_overdue_query(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        exam.examined_at = timezone.now() - timedelta(days=10)
        exam.save()
        FollowUpRecommendation.objects.create(
            examination=exam,
            patient=patient,
            required=True,
            due_date=timezone.localdate() - timedelta(days=1),
        )
        qs = FollowUpRecommendation.objects.due()
        self.assertEqual(qs.count(), 1)


class PermissionTests(ClinicTestCase):
    def test_optometrist_allowed(self):
        self.assertTrue(self.clinician.has_perm("clinical.add_clinicalexamination"))
        self.assertTrue(self.clinician.has_perm("clinical.change_clinicalexamination"))
        self.assertTrue(self.clinician.has_perm("clinical.finalize_examination"))

    def test_ophthalmologist_allowed(self):
        User = get_user_model()
        ophth = User.objects.create_user(username="ophth", password="test", role=StaffRole.OPHTHALMOLOGIST)
        ophth.groups.add(Group.objects.get(name=StaffRole.OPHTHALMOLOGIST))
        self.assertTrue(ophth.has_perm("clinical.add_clinicalexamination"))

    def test_nurse_limited(self):
        User = get_user_model()
        nurse = User.objects.create_user(username="nurse", password="test", role=StaffRole.NURSE)
        nurse.groups.add(Group.objects.get(name=StaffRole.NURSE))
        self.assertFalse(nurse.has_perm("clinical.add_clinicalexamination"))
        self.assertTrue(nurse.has_perm("clinical.add_visualacuity"))

    def test_receptionist_denied_clinical_modification(self):
        self.assertFalse(self.receptionist.has_perm("clinical.add_clinicalexamination"))
        self.assertFalse(self.receptionist.has_perm("clinical.change_clinicalexamination"))

    def test_optician_limited(self):
        self.assertFalse(self.accountant.has_perm("clinical.add_clinicalexamination"))
        self.assertFalse(self.accountant.has_perm("clinical.view_clinicalexamination"))


class PatientProfileClinicalHistoryTests(ClinicTestCase):
    def test_authorized_clinical_history_visibility(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        self.client.force_login(self.clinician)
        response = self.client.get(reverse("patients:detail", args=[patient.pk]), {"tab": "examinations"})
        self.assertContains(response, exam.visit.visit_number)

    def test_unauthorized_clinical_history_restriction(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        self.client.force_login(self.receptionist)
        response = self.client.get(reverse("patients:detail", args=[patient.pk]))
        self.assertNotContains(response, "Eye examinations")


class AuditTests(ClinicTestCase):
    def test_clinical_action_logged(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        from clinic.models import AuditLog
        self.assertTrue(AuditLog.objects.filter(action="consultation.started", resource_id=str(exam.pk)).exists())

    def test_clinical_notes_not_exposed_in_audit(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        exam.chief_complaint = "Sensitive complaint"
        exam.save()
        from clinic.models import AuditLog
        log = AuditLog.objects.filter(action="consultation.started", resource_id=str(exam.pk)).first()
        self.assertIsNotNone(log)
        self.assertNotIn("Sensitive complaint", str(log.metadata))


class FinalizationIntegrityTests(ClinicTestCase):
    def test_already_finalized_cannot_be_finalized_again(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        exam.chief_complaint = "Test"
        exam.save()
        add_primary_diagnosis(exam, self.clinician)
        finalize_examination(exam, self.clinician)
        with self.assertRaises(Exception):
            finalize_examination(exam, self.clinician)

    def test_no_duplicate_primary_examination_for_visit(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        start_consultation(visit, self.clinician)
        with self.assertRaises(Exception):
            ClinicalExamination.objects.create(visit=visit, patient=patient, practitioner=self.clinician, created_by=self.clinician)

    def test_ordinary_edit_endpoint_cannot_alter_finalized(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        exam.chief_complaint = "Test"
        exam.save()
        add_primary_diagnosis(exam, self.clinician)
        finalize_examination(exam, self.clinician)
        exam.chief_complaint = "Changed"
        with self.assertRaises(Exception):
            exam.save()


class ConsultationSecurityAndAssignmentTests(ClinicTestCase):
    def test_start_assigns_unassigned_visit_and_syncs_appointment(self):
        appointment = self.make_appointment(practitioner=None)
        visit = Visit.objects.create(
            patient=appointment.patient,
            appointment=appointment,
            practitioner=None,
            created_by=self.receptionist,
        )
        exam = start_consultation(visit, self.clinician)
        visit.refresh_from_db()
        appointment.refresh_from_db()
        self.assertEqual(visit.practitioner, self.clinician)
        self.assertEqual(exam.practitioner, self.clinician)
        self.assertEqual(appointment.status, appointment.Status.IN_CONSULTATION)

    def test_practitioner_cannot_take_another_practitioners_visit(self):
        User = get_user_model()
        other = User.objects.create_user(username="other-clinician", role=StaffRole.OPHTHALMOLOGIST)
        other.groups.add(Group.objects.get(name=StaffRole.OPHTHALMOLOGIST))
        visit = Visit.objects.create(patient=self.make_patient(), practitioner=other, created_by=self.receptionist)
        with self.assertRaisesMessage(Exception, "assigned to another practitioner"):
            start_consultation(visit, self.clinician)
        self.assertFalse(ClinicalExamination.objects.filter(visit=visit).exists())

    def test_workspace_get_does_not_create_examination(self):
        visit = Visit.objects.create(patient=self.make_patient(), practitioner=self.clinician, created_by=self.receptionist)
        self.client.force_login(self.clinician)
        response = self.client.get(reverse("clinical:consultation", args=[visit.pk]))
        self.assertEqual(response.status_code, 404)
        self.assertFalse(ClinicalExamination.objects.filter(visit=visit).exists())

    def test_other_practitioner_cannot_open_draft_workspace(self):
        visit = Visit.objects.create(patient=self.make_patient(), created_by=self.receptionist)
        start_consultation(visit, self.clinician)
        User = get_user_model()
        other = User.objects.create_user(username="ophthalmologist-2", role=StaffRole.OPHTHALMOLOGIST)
        other.groups.add(Group.objects.get(name=StaffRole.OPHTHALMOLOGIST))
        self.client.force_login(other)
        self.assertEqual(self.client.get(reverse("clinical:consultation", args=[visit.pk])).status_code, 403)
        patient_response = self.client.get(reverse("patients:detail", args=[visit.patient.pk]))
        self.assertNotIn(visit.clinical_examination, patient_response.context["examinations"])

    def test_diagnosis_search_requires_authentication(self):
        response = self.client.get(reverse("clinical:ajax_diagnoses"), {"q": "myopia"})
        self.assertEqual(response.status_code, 302)


class NurseObservationWorkflowTests(ClinicTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        User = get_user_model()
        cls.nurse = User.objects.create_user(username="clinical-nurse", role=StaffRole.NURSE)
        cls.nurse.groups.add(Group.objects.get(name=StaffRole.NURSE))

    def test_nurse_records_observations_without_starting_consultation(self):
        visit = Visit.objects.create(patient=self.make_patient(), practitioner=self.clinician, created_by=self.receptionist)
        self.client.force_login(self.nurse)
        response = self.client.post(reverse("clinical:preconsultation_start", args=[visit.pk]))
        self.assertRedirects(response, reverse("clinical:consultation", args=[visit.pk]))
        visit.refresh_from_db()
        self.assertEqual(visit.status, Visit.Status.WAITING)
        response = self.client.post(
            reverse("clinical:consultation", args=[visit.pk]),
            {"section": "visual_acuity", "od_distance_unaided": "6/9", "os_distance_unaided": "6/12"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(visit.clinical_examination.visual_acuity.od_distance_unaided, "6/9")

    def test_nurse_cannot_save_history_or_diagnosis(self):
        visit = Visit.objects.create(patient=self.make_patient(), practitioner=self.clinician, created_by=self.receptionist)
        prepare_preconsultation(visit, self.nurse)
        self.client.force_login(self.nurse)
        response = self.client.post(
            reverse("clinical:consultation", args=[visit.pk]),
            {"section": "history", "chief_complaint": "Should not save"},
        )
        self.assertEqual(response.status_code, 302)
        visit.clinical_examination.refresh_from_db()
        self.assertEqual(visit.clinical_examination.chief_complaint, "")

    def test_nurse_needs_assigned_practitioner(self):
        visit = Visit.objects.create(patient=self.make_patient(), practitioner=None, created_by=self.receptionist)
        with self.assertRaisesMessage(Exception, "Assign an optometrist or ophthalmologist"):
            prepare_preconsultation(visit, self.nurse)


class WorkspacePersistenceTests(ClinicTestCase):
    def setUp(self):
        super().setUp()
        self.visit = Visit.objects.create(patient=self.make_patient(), practitioner=self.clinician, created_by=self.receptionist)
        self.exam = start_consultation(self.visit, self.clinician)
        self.client.force_login(self.clinician)

    def test_native_date_inputs_render_iso_values(self):
        response = self.client.get(
            reverse("clinical:consultation", args=[self.visit.pk]) + "?edit=prescription",
            HTTP_HX_REQUEST="true",
        )
        today = timezone.localdate()
        self.assertContains(response, f'value="{today.isoformat()}"')
        expected_expiry = today + timedelta(days=self.configuration.default_prescription_validity_days)
        self.assertContains(response, f'value="{expected_expiry.isoformat()}"')

    def test_invalid_visual_acuity_is_preserved_with_error(self):
        response = self.client.post(
            reverse("clinical:consultation", args=[self.visit.pk]),
            {"section": "visual_acuity", "od_distance_unaided": "6/x", "os_distance_unaided": "6/9"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "6/x")
        self.assertContains(response, "clinical acuity notation")

    def test_posterior_findings_save_for_each_eye(self):
        self.client.post(
            reverse("clinical:consultation", args=[self.visit.pk]),
            {"section": "findings_od", "posterior_normal": "True", "optic_disc": "Healthy rim", "cup_disc_ratio": "0.35", "macula": "Flat", "vessels": "Normal", "retina": "Attached", "vitreous": "Clear", "fundus_notes": "OD note"},
        )
        self.client.post(
            reverse("clinical:consultation", args=[self.visit.pk]),
            {"section": "findings_os", "posterior_normal": "False", "optic_disc": "Tilted", "cup_disc_ratio": "0.55", "macula": "Flat", "vessels": "Normal", "retina": "Attached", "vitreous": "Clear", "fundus_notes": "OS note"},
        )
        od = self.exam.eye_findings.get(eye="od")
        os = self.exam.eye_findings.get(eye="os")
        self.assertEqual(od.optic_disc, "Healthy rim")
        self.assertEqual(os.optic_disc, "Tilted")
        self.assertNotEqual(od.fundus_notes, os.fundus_notes)

    def test_custom_diagnosis_can_be_primary_then_reassigned(self):
        self.client.post(
            reverse("clinical:consultation", args=[self.visit.pk]),
            {"section": "diagnosis_add", "custom_name": "Compound myopic astigmatism", "is_primary": "on", "notes": ""},
        )
        first = self.exam.diagnoses.get()
        second = Diagnosis.objects.create(name="Dry eye disease")
        self.client.post(
            reverse("clinical:consultation", args=[self.visit.pk]),
            {"section": "diagnosis_add", "diagnosis": second.pk, "is_primary": "on", "custom_name": "", "notes": ""},
        )
        first.refresh_from_db()
        self.assertFalse(first.is_primary)
        self.assertTrue(self.exam.diagnoses.get(diagnosis=second).is_primary)

    def test_prescription_uses_clinic_default_expiry_and_is_audited(self):
        from clinic.models import AuditLog

        self.configuration.default_prescription_validity_days = 180
        self.configuration.save(update_fields=["default_prescription_validity_days"])
        response = self.client.post(
            reverse("clinical:consultation", args=[self.visit.pk]),
            {"section": "prescription", "prescription_type": "distance", "issue_date": timezone.localdate(), "od_sphere": "0.00", "os_sphere": "-1.25"},
        )
        self.assertEqual(response.status_code, 302)
        prescription = self.exam.eyeglass_prescription
        self.assertEqual(prescription.valid_until, timezone.localdate() + timedelta(days=180))
        self.assertTrue(AuditLog.objects.filter(action="prescription.created", resource_id=str(prescription.pk)).exists())

    def test_first_referral_is_audited_as_created(self):
        from clinic.models import AuditLog

        response = self.client.post(
            reverse("clinical:consultation", args=[self.visit.pk]),
            {
                "section": "assessment",
                "referral_required": "on",
                "referred_to": "Ophthalmologist",
                "referral_facility": "Referral Centre",
                "referral_reason": "Retinal review",
                "referral_urgency": "soon",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(AuditLog.objects.filter(action="referral.created", resource_id=str(self.exam.pk)).exists())


class FinalizationAndRecordProtectionTests(ClinicTestCase):
    def setUp(self):
        super().setUp()
        self.visit = Visit.objects.create(patient=self.make_patient(), practitioner=self.clinician, created_by=self.receptionist)
        self.exam = start_consultation(self.visit, self.clinician)
        self.exam.chief_complaint = "Blurred distance vision"
        self.exam.save()

    def test_finalization_requires_primary_diagnosis(self):
        with self.assertRaisesMessage(Exception, "Exactly one primary diagnosis"):
            finalize_examination(self.exam, self.clinician)

    def test_finalization_records_user_but_does_not_complete_visit(self):
        add_primary_diagnosis(self.exam, self.clinician)
        finalize_examination(self.exam, self.clinician)
        self.exam.refresh_from_db()
        self.visit.refresh_from_db()
        self.assertEqual(self.exam.finalized_by, self.clinician)
        self.assertEqual(self.visit.status, Visit.Status.IN_CONSULTATION)

    def test_related_clinical_records_are_locked_after_finalization(self):
        add_primary_diagnosis(self.exam, self.clinician)
        visual_acuity = self.exam.visual_acuity
        prescription = EyeglassPrescription.objects.create(
            examination=self.exam,
            patient=self.visit.patient,
            visit=self.visit,
            prescriber=self.clinician,
            od_sphere=0,
            status=EyeglassPrescription.Status.CANCELLED,
        )
        finalize_examination(self.exam, self.clinician)
        visual_acuity.od_distance_unaided = "6/6"
        with self.assertRaisesMessage(Exception, "finalized examination"):
            visual_acuity.save()
        prescription.notes = "Attempted change"
        with self.assertRaisesMessage(Exception, "finalized examination"):
            prescription.save()

    def test_complete_visit_requires_finalized_examination(self):
        with self.assertRaisesMessage(Exception, "Finalize the clinical examination"):
            complete_visit(self.visit, self.clinician)

    def test_explicit_completion_updates_linked_appointment(self):
        appointment = self.make_appointment(patient=self.visit.patient)
        self.visit.appointment = appointment
        self.visit.save(update_fields=["appointment"])
        add_primary_diagnosis(self.exam, self.clinician)
        finalize_examination(self.exam, self.clinician)
        complete_visit(self.visit, self.clinician)
        self.visit.refresh_from_db()
        appointment.refresh_from_db()
        self.assertEqual(self.visit.status, Visit.Status.COMPLETED)
        self.assertEqual(appointment.status, appointment.Status.COMPLETED)


class ClinicalQueryServiceTests(ClinicTestCase):
    def _follow_up(self, due_date):
        visit = Visit.objects.create(patient=self.make_patient(), practitioner=self.clinician, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        return FollowUpRecommendation.objects.create(examination=exam, patient=visit.patient, required=True, due_date=due_date)

    def test_follow_up_due_today_due_soon_and_overdue_are_distinct(self):
        today = timezone.localdate()
        due_today = self._follow_up(today)
        due_soon = self._follow_up(today + timedelta(days=5))
        overdue_exam = start_consultation(
            Visit.objects.create(patient=self.make_patient(), practitioner=self.clinician, created_by=self.receptionist),
            self.clinician,
        )
        overdue_exam.examined_at = timezone.now() - timedelta(days=10)
        overdue_exam.save(update_fields=["examined_at", "updated_at"])
        overdue = FollowUpRecommendation.objects.create(
            examination=overdue_exam,
            patient=overdue_exam.patient,
            required=True,
            due_date=today - timedelta(days=1),
        )
        self.assertQuerySetEqual(FollowUpRecommendation.objects.due_today(), [due_today])
        self.assertQuerySetEqual(FollowUpRecommendation.objects.due_soon(days=7), [due_soon])
        self.assertQuerySetEqual(FollowUpRecommendation.objects.overdue(), [overdue])

    def test_active_past_expiry_has_expired_lifecycle(self):
        visit = Visit.objects.create(patient=self.make_patient(), practitioner=self.clinician, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        prescription = EyeglassPrescription.objects.create(
            examination=exam,
            patient=visit.patient,
            visit=visit,
            prescriber=self.clinician,
            od_sphere=0,
            issue_date=timezone.localdate() - timedelta(days=400),
            valid_until=timezone.localdate() - timedelta(days=1),
            status=EyeglassPrescription.Status.ACTIVE,
        )
        self.assertEqual(prescription.lifecycle_status, EyeglassPrescription.Status.EXPIRED)
        self.assertIn(prescription, EyeglassPrescription.objects.expired())


class RoleAndClinicalObjectPermissionTests(ClinicTestCase):
    def _role_user(self, username, role):
        User = get_user_model()
        user = User.objects.create_user(username=username, role=role)
        user.groups.add(Group.objects.get(name=role))
        return user

    def test_role_permission_matrix(self):
        ophthalmologist = self._role_user("role-ophth", StaffRole.OPHTHALMOLOGIST)
        nurse = self._role_user("role-nurse", StaffRole.NURSE)
        optician = self._role_user("role-optician", StaffRole.OPTICIAN)
        pharmacist = self._role_user("role-pharmacist", StaffRole.PHARMACIST)
        self.assertTrue(ophthalmologist.has_perm("clinical.finalize_examination"))
        self.assertTrue(nurse.has_perm("clinical.record_preconsult_observations"))
        self.assertFalse(nurse.has_perm("clinical.add_examinationdiagnosis"))
        self.assertTrue(optician.has_perm("clinical.view_finalized_prescription"))
        self.assertFalse(optician.has_perm("clinical.view_clinicalexamination"))
        self.assertFalse(pharmacist.has_perm("clinical.view_finalized_prescription"))
        self.assertFalse(self.accountant.has_perm("clinical.view_clinicalexamination"))
        self.assertFalse(self.receptionist.has_perm("clinical.view_clinicalexamination"))
        self.assertTrue(self.administrator.has_perm("clinical.amend_finalized_examination"))

    def test_optician_can_print_only_finalized_prescription(self):
        optician = self._role_user("print-optician", StaffRole.OPTICIAN)
        visit = Visit.objects.create(patient=self.make_patient(), practitioner=self.clinician, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        exam.chief_complaint = "Blurred vision"
        exam.save()
        add_primary_diagnosis(exam, self.clinician)
        prescription = EyeglassPrescription.objects.create(
            examination=exam, patient=visit.patient, visit=visit, prescriber=self.clinician, od_sphere=-1,
        )
        self.client.force_login(optician)
        self.assertEqual(self.client.get(reverse("clinical:prescription_print", args=[prescription.pk])).status_code, 404)
        finalize_examination(exam, self.clinician)
        finalize_prescription(prescription, self.clinician)
        response = self.client.get(reverse("clinical:prescription_print", args=[prescription.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.configuration.name)
        self.assertNotContains(response, "Clinical notes")

    def test_receptionist_patient_context_contains_no_clinical_querysets(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, practitioner=self.clinician, created_by=self.receptionist)
        start_consultation(visit, self.clinician)
        self.client.force_login(self.receptionist)
        response = self.client.get(reverse("patients:detail", args=[patient.pk]))
        self.assertFalse(response.context["can_view_clinical_history"])
        self.assertEqual(list(response.context["examinations"]), [])
        self.assertEqual(list(response.context["follow_ups"]), [])


class ClinicalRegisterIntegrationTests(ClinicTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        User = get_user_model()
        cls.nurse = User.objects.create_user(username="register-nurse", role=StaffRole.NURSE)
        cls.nurse.groups.add(Group.objects.get(name=StaffRole.NURSE))
        cls.optician = User.objects.create_user(username="register-optician", role=StaffRole.OPTICIAN)
        cls.optician.groups.add(Group.objects.get(name=StaffRole.OPTICIAN))

    def _finalized_record(self, note="Private clinical narrative", *, patient_overrides=None, prescription_values=None):
        visit = Visit.objects.create(
            patient=self.make_patient(**(patient_overrides or {})), practitioner=self.clinician, created_by=self.receptionist
        )
        exam = start_consultation(visit, self.clinician)
        exam.chief_complaint = "Blurred vision"
        exam.clinical_notes = note
        exam.save()
        add_primary_diagnosis(exam, self.clinician, "Myopia")
        rx_fields = {"od_sphere": -1, "os_sphere": -1.25, "notes": "Use for spectacles"}
        rx_fields.update(prescription_values or {})
        prescription = EyeglassPrescription.objects.create(
            examination=exam, patient=visit.patient, visit=visit, prescriber=self.clinician,
            **rx_fields,
        )
        FollowUpRecommendation.objects.create(
            examination=exam, patient=visit.patient, required=True,
            due_date=timezone.localdate() + timedelta(days=14), reason="Refraction review",
        )
        finalize_examination(exam, self.clinician)
        finalize_prescription(prescription, self.clinician)
        prescription.refresh_from_db()
        return visit, exam, prescription

    def test_named_register_routes_resolve_and_render_for_clinician(self):
        self._finalized_record()
        self.client.force_login(self.clinician)
        for route in ("consultation_list", "examination_list", "prescription_list", "follow_up_list"):
            with self.subTest(route=route):
                self.assertEqual(self.client.get(reverse(f"clinical:{route}")).status_code, 200)

    def test_sidebar_targets_real_clinical_pages(self):
        self.client.force_login(self.clinician)
        response = self.client.get(reverse("dashboard:home"))
        self.assertContains(response, f'href="{reverse("clinical:consultation_list")}"')
        self.assertContains(response, f'href="{reverse("clinical:examination_list")}"')
        self.assertContains(response, f'href="{reverse("clinical:prescription_list")}"')
        self.assertContains(response, f'href="{reverse("clinical:follow_up_list")}"')
        self.assertNotContains(response, ">Observations</a>")

    def test_nurse_uses_workspace_queue_without_fake_clinical_link(self):
        self.client.force_login(self.nurse)
        response = self.client.get(reverse("dashboard:home"))
        self.assertContains(response, f'href="{reverse("visits:queue")}"')
        self.assertNotContains(response, ">Observations</a>")
        self.assertNotContains(response, ">Clinical records</a>")
        self.assertEqual(self.client.get(reverse("clinical:examination_list")).status_code, 403)

    def test_reception_cannot_open_any_clinical_register(self):
        self.client.force_login(self.receptionist)
        for route in ("consultation_list", "examination_list", "prescription_list", "follow_up_list"):
            with self.subTest(route=route):
                self.assertEqual(self.client.get(reverse(f"clinical:{route}")).status_code, 403)

    def test_optician_sees_only_prescription_register_and_safe_detail(self):
        _, exam, prescription = self._finalized_record()
        self.client.force_login(self.optician)
        dashboard = self.client.get(reverse("dashboard:home"))
        self.assertContains(dashboard, f'href="{reverse("clinical:prescription_list")}"')
        self.assertNotContains(dashboard, ">Clinical records</a>")
        self.assertEqual(self.client.get(reverse("clinical:examination_detail", args=[exam.pk])).status_code, 403)
        detail = self.client.get(reverse("clinical:prescription_detail", args=[prescription.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, prescription.prescription_number)
        self.assertNotContains(detail, "Use for spectacles")
        self.assertNotContains(detail, "Private clinical narrative")

    def test_printed_issue_wraps_long_names_preserves_zero_and_omits_internal_notes(self):
        long_first = "Alexandria" * 7
        long_last = "Mensah" * 10
        _visit, _exam, prescription = self._finalized_record(
            patient_overrides={"first_name": long_first, "last_name": long_last},
            prescription_values={"od_sphere": 0, "os_sphere": None, "notes": "Internal dispensing note"},
        )
        issue = prescription.issues.get()
        self.client.force_login(self.optician)
        response = self.client.get(
            reverse("clinical:prescription_print", args=[prescription.pk]),
            {"version": issue.version},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, long_first)
        self.assertContains(response, long_last)
        self.assertContains(response, "+0.00 D")
        self.assertContains(response, "—")
        self.assertContains(response, "@page { size: A4")
        self.assertContains(response, "window.print()")
        self.assertNotContains(response, "Internal dispensing note")
        self.assertNotContains(response, "Private clinical narrative")

    def test_optician_cannot_see_draft_prescription(self):
        visit = Visit.objects.create(patient=self.make_patient(), practitioner=self.clinician, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        prescription = EyeglassPrescription.objects.create(
            examination=exam, patient=visit.patient, visit=visit, prescriber=self.clinician, od_sphere=0,
        )
        self.client.force_login(self.optician)
        self.assertEqual(self.client.get(reverse("clinical:prescription_detail", args=[prescription.pk])).status_code, 404)
        self.assertNotContains(self.client.get(reverse("clinical:prescription_list")), prescription.prescription_number)

    def test_clinician_register_does_not_expose_other_practitioner_draft(self):
        User = get_user_model()
        other = User.objects.create_user(username="register-other", role=StaffRole.OPHTHALMOLOGIST)
        other.groups.add(Group.objects.get(name=StaffRole.OPHTHALMOLOGIST))
        visit = Visit.objects.create(patient=self.make_patient(), practitioner=other, created_by=self.receptionist)
        exam = start_consultation(visit, other)
        self.client.force_login(self.clinician)
        response = self.client.get(reverse("clinical:examination_list"))
        self.assertNotContains(response, exam.visit.visit_number)

    def test_register_filters_find_expected_records(self):
        visit, exam, prescription = self._finalized_record()
        self.client.force_login(self.clinician)
        self.assertContains(self.client.get(reverse("clinical:consultation_list"), {"q": visit.visit_number}), visit.visit_number)
        self.assertContains(self.client.get(reverse("clinical:examination_list"), {"q": "Myopia"}), visit.visit_number)
        self.assertContains(self.client.get(reverse("clinical:prescription_list"), {"q": prescription.prescription_number}), prescription.prescription_number)
        self.assertContains(self.client.get(reverse("clinical:follow_up_list"), {"due": "soon"}), "Refraction review")

    def test_unassigned_waiting_visit_renders_start_but_invalid_in_consultation_visit_does_not(self):
        waiting = Visit.objects.create(patient=self.make_patient(), practitioner=None, created_by=self.receptionist)
        invalid = Visit.objects.create(
            patient=self.make_patient(), practitioner=None, status=Visit.Status.IN_CONSULTATION,
            created_by=self.receptionist,
        )
        self.client.force_login(self.clinician)
        response = self.client.get(reverse("clinical:consultation_list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse("clinical:consultation_start", args=[waiting.pk]))
        self.assertNotContains(response, reverse("clinical:consultation_start", args=[invalid.pk]))
