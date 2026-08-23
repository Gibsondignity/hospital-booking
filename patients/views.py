from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from clinic.auth import clinic_permission_required
from clinic.services import log_event

from clinical.models import ClinicalExamination, EyeglassPrescription, FollowUpRecommendation, Refraction

from .forms import PatientForm, PatientMedicalHistoryForm
from .models import Patient, PatientMedicalHistory


@clinic_permission_required("patients.view_patient")
def patient_list(request):
    query = request.GET.get("q", "")
    patients = Patient.objects.filter(is_active=True).search(query)
    page = Paginator(patients, 20).get_page(request.GET.get("page"))
    return render(request, "patients/list.html", {"page_obj": page, "query": query})


@clinic_permission_required("patients.add_patient")
def patient_create(request):
    form = PatientForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        patient = form.save(commit=False)
        patient.registered_by = request.user
        patient.save()
        log_event(actor=request.user, action="patient.created", resource=patient)
        messages.success(request, f"Patient {patient.patient_number} registered successfully.")
        return redirect(patient)
    return render(request, "patients/form.html", {"form": form, "page_title": "Register patient", "duplicate_candidates": getattr(form, "duplicate_candidates", [])})


@clinic_permission_required("patients.view_patient")
def patient_detail(request, pk):
    patient = get_object_or_404(Patient, pk=pk)
    visits = patient.visits.select_related("practitioner").order_by("-checked_in_at")[:10]
    appointments = patient.appointments.select_related("practitioner").order_by("-appointment_date", "-appointment_time")[:10]
    medical_history = None
    if request.user.has_perm("patients.view_sensitive_history"):
        medical_history = PatientMedicalHistory.objects.filter(patient=patient).first()
    upcoming_appointment = patient.appointments.filter(appointment_date__gte=timezone.localdate(), status__in=["scheduled", "confirmed"]).order_by("appointment_date", "appointment_time").first()
    can_view_clinical_history = request.user.has_perm("clinical.view_clinicalexamination")
    can_view_prescriptions = request.user.has_perm("clinical.view_finalized_prescription")
    examinations = ClinicalExamination.objects.none()
    refractions = Refraction.objects.none()
    follow_ups = FollowUpRecommendation.objects.none()
    if can_view_clinical_history:
        clinical_scope = Q(status=ClinicalExamination.Status.FINALIZED)
        if request.user.is_clinician:
            clinical_scope |= Q(practitioner=request.user)
        if request.user.is_clinic_administrator:
            clinical_scope = Q()
        accessible_examinations = ClinicalExamination.objects.filter(clinical_scope, patient=patient)
        examinations = (
            accessible_examinations
            .select_related("visit", "practitioner")
            .prefetch_related("diagnoses__diagnosis")
            .order_by("-examined_at")[:10]
        )
        refractions = (
            Refraction.objects.filter(
                examination__patient=patient,
                examination__status=ClinicalExamination.Status.FINALIZED,
                stage=Refraction.Stage.SUBJECTIVE,
            )
            .select_related("examination", "examination__visit")
            .order_by("-examination__examined_at")[:10]
        )
        follow_ups = (
            FollowUpRecommendation.objects.filter(
                patient=patient,
                examination__in=accessible_examinations,
            )
            .select_related("examination")
            .order_by("-due_date")[:10]
        )
    prescriptions = EyeglassPrescription.objects.none()
    if can_view_prescriptions:
        prescriptions = (
            EyeglassPrescription.objects.filter(
                patient=patient,
                examination__status=ClinicalExamination.Status.FINALIZED,
                status__in=[
                    EyeglassPrescription.Status.ACTIVE,
                    EyeglassPrescription.Status.EXPIRED,
                    EyeglassPrescription.Status.SUPERSEDED,
                ],
            )
            .select_related("examination")
            .order_by("-issue_date")[:10]
        )
    optical_orders = []
    can_view_optical = request.user.has_perm("optical.view_opticalorder")
    if can_view_optical:
        from optical.models import OpticalOrder
        optical_orders = (
            OpticalOrder.objects.filter(patient=patient)
            .select_related("prescription", "assigned_optician")
            .prefetch_related("items__frame", "items__lens_product")
            .order_by("-order_date", "-created_at")[:20]
        )
    context = {
        "patient": patient,
        "visits": visits,
        "appointments": appointments,
        "last_visit": visits.first(),
        "upcoming_appointment": upcoming_appointment,
        "medical_history": medical_history,
        "examinations": examinations,
        "refractions": refractions,
        "prescriptions": prescriptions,
        "follow_ups": follow_ups,
        "can_view_clinical_history": can_view_clinical_history,
        "can_view_prescriptions": can_view_prescriptions,
        "can_view_optical": can_view_optical,
        "optical_orders": optical_orders,
        "active_tab": request.GET.get("tab", "overview"),
    }
    return render(request, "patients/detail.html", context)


@clinic_permission_required("patients.change_patient")
def patient_update(request, pk):
    patient = get_object_or_404(Patient, pk=pk)
    form = PatientForm(request.POST or None, request.FILES or None, instance=patient)
    if request.method == "POST" and form.is_valid():
        patient = form.save()
        log_event(actor=request.user, action="patient.updated", resource=patient)
        messages.success(request, "Patient information updated.")
        return redirect(patient)
    return render(request, "patients/form.html", {"form": form, "page_title": "Update patient", "patient": patient, "duplicate_candidates": getattr(form, "duplicate_candidates", [])})


@clinic_permission_required("patients.change_patientmedicalhistory")
def medical_history_update(request, pk):
    patient = get_object_or_404(Patient, pk=pk)
    history, _ = PatientMedicalHistory.objects.get_or_create(patient=patient)
    form = PatientMedicalHistoryForm(request.POST or None, instance=history)
    if request.method == "POST" and form.is_valid():
        history = form.save()
        log_event(actor=request.user, action="patient.medical_history_updated", resource=history)
        messages.success(request, "Medical history updated.")
        return redirect(patient)
    return render(request, "shared/form.html", {"form": form, "page_title": f"Medical history · {patient.full_name}", "submit_label": "Save medical history"})
