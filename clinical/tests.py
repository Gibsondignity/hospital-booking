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
    get_or_create_related,
    get_previous_prescription,
    start_consultation,
)
from visits.models import Visit


class ConsultationWorkflowTests(ClinicTestCase):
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
        exam.examined_at = timezone.localdate() - timedelta(days=10)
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
        finalize_examination(exam, self.clinician)
        exam.chief_complaint = "Changed"
        with self.assertRaises(Exception):
            exam.save()
