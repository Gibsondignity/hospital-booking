"""Explicit role-to-permission policy, backed by Django groups."""

from accounts.models import StaffRole

PATIENT_BASIC = ["patients.view_patient", "patients.add_patient", "patients.change_patient"]
APPOINTMENT_BASIC = ["appointment.view_appointment", "appointment.add_appointment", "appointment.change_appointment"]
PUBLIC_REQUESTS = ["appointment.manage_appointment_requests"]
SMS_HISTORY = ["clinic.view_clinic_sms_history", "clinic.reconcile_clinic_sms"]
VISIT_RECEPTION = ["visits.view_visit", "visits.add_visit"]
CLINICAL = ["patients.view_sensitive_history", "patients.view_patientmedicalhistory", "patients.change_patientmedicalhistory", "visits.change_visit"]
CLINICAL_MODELS = ("clinicalexamination", "visualacuity", "refraction", "eyemeasurement", "eyefinding", "diagnosis", "examinationdiagnosis", "eyeglassprescription", "followuprecommendation")
CLINICAL += [f"clinical.{action}_{model}" for model in CLINICAL_MODELS for action in ("view", "add", "change")]
CLINICAL += [
    "clinical.finalize_examination", "clinical.finalize_prescription",
    "clinical.view_finalized_prescription", "clinical.release_patient_summary",
    "clinical.view_patient_summary",
]
NURSING = ["clinical.record_preconsult_observations"] + [f"clinical.{action}_{model}" for model in ("visualacuity", "eyemeasurement") for action in ("view", "add", "change")]
OPTICAL_READ = [
    "optical.view_opticalorder", "optical.view_opticalorderitem", "optical.view_opticalorderstatushistory",
    "optical.view_frame", "optical.view_lensproduct", "optical.view_lensfeature", "optical.view_collectionrecord",
    "optical.view_collectionrecordline",
]
OPTICAL_OPERATIONS = OPTICAL_READ + [
    "optical.add_opticalorder", "optical.change_opticalorder", "optical.add_opticalorderitem", "optical.change_opticalorderitem",
    "optical.delete_opticalorderitem", "optical.add_opticalorderstatushistory", "optical.add_qualitycheck", "optical.view_qualitycheck",
    "optical.add_collectionrecord", "optical.confirm_optical_order", "optical.manage_optical_production",
    "optical.perform_optical_quality_check", "optical.mark_optical_ready", "optical.collect_optical_order", "optical.cancel_optical_order",
    "optical.correct_collection_date",
    "optical.view_inventorymovement", "optical.view_opticallab",
    "clinical.view_finalized_prescription", "patients.view_patient", "visits.view_visit",
]

ROLE_PERMISSIONS = {
    StaffRole.SYSTEM_ADMIN: "all",
    StaffRole.CLINIC_ADMIN: "all",
    StaffRole.OPTOMETRIST: PATIENT_BASIC + APPOINTMENT_BASIC + VISIT_RECEPTION + CLINICAL + OPTICAL_READ,
    StaffRole.OPHTHALMOLOGIST: PATIENT_BASIC + APPOINTMENT_BASIC + VISIT_RECEPTION + CLINICAL + OPTICAL_READ,
    StaffRole.NURSE: PATIENT_BASIC + APPOINTMENT_BASIC + VISIT_RECEPTION + ["patients.view_sensitive_history", "patients.view_patientmedicalhistory"] + NURSING,
    StaffRole.RECEPTIONIST: PATIENT_BASIC + APPOINTMENT_BASIC + PUBLIC_REQUESTS + VISIT_RECEPTION + OPTICAL_READ + SMS_HISTORY,
    StaffRole.OPTICIAN: OPTICAL_OPERATIONS + ["appointment.view_appointment"],
    StaffRole.PHARMACIST: ["patients.view_patient", "visits.view_visit"],
    StaffRole.ACCOUNTANT: ["patients.view_patient", "appointment.view_appointment", "visits.view_visit"] + OPTICAL_READ,
}
