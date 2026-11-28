from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.views.decorators.http import require_GET
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.dateparse import parse_date
from django.utils import timezone

from clinic.auth import clinic_permission_required
from clinic.services import log_event
from dashboard.modal import form_saved_response, render_dashboard_form

from clinical.models import ClinicalExamination, EyeglassPrescriptionIssue, FollowUpRecommendation, Refraction

from .forms import PatientForm, PatientMedicalHistoryForm
from .models import Patient, PatientMedicalHistory
from .registration import patient_for_registration_key, register_patient


@clinic_permission_required("patients.view_patient")
def patient_list(request):
    query = request.GET.get("q", "").strip()
    status = request.GET.get("status", "active").strip()
    registered_from = parse_date(request.GET.get("registered_from", ""))
    registered_to = parse_date(request.GET.get("registered_to", ""))
    sort = request.GET.get("sort", "newest").strip()

    patients = Patient.objects.all()
    if status == "inactive":
        patients = patients.filter(is_active=False)
    elif status != "all":
        status = "active"
        patients = patients.filter(is_active=True)

    patients = patients.search(query)
    if registered_from:
        patients = patients.filter(registered_at__date__gte=registered_from)
    if registered_to:
        patients = patients.filter(registered_at__date__lte=registered_to)

    if sort == "oldest":
        patients = patients.order_by("registered_at", "pk")
    elif sort == "name":
        patients = patients.order_by("last_name", "first_name", "pk")
    else:
        sort = "newest"
        patients = patients.order_by("-registered_at", "-pk")

    page = Paginator(patients, 20).get_page(request.GET.get("page"))
    filters = request.GET.copy()
    filters.pop("page", None)
    return render(request, "patients/list.html", {
        "page_obj": page,
        "query": query,
        "selected_status": status,
        "registered_from": registered_from.isoformat() if registered_from else "",
        "registered_to": registered_to.isoformat() if registered_to else "",
        "selected_sort": sort,
        "pagination_query": filters.urlencode(),
    })


@clinic_permission_required("patients.view_patient")
@require_GET
def patient_lookup(request):
    query = (request.GET.get("q") or request.GET.get("patient_search") or "").strip()[:80]
    if len(query) < 2:
        return render(request, "patients/_search_results.html", {"query": query, "page_obj": None})
    matches = Patient.objects.filter(is_active=True).search(query).order_by("last_name", "first_name", "patient_number")
    page = Paginator(matches, 8).get_page(request.GET.get("page"))
    return render(request, "patients/_search_results.html", {"query": query, "page_obj": page})


@clinic_permission_required("patients.add_patient")
def patient_create(request):
    if request.method == "POST":
        replay = patient_for_registration_key(request.POST.get("registration_key"))
        if replay:
            messages.info(request, f"Patient {replay.patient_number} was already registered from this form.")
            return form_saved_response(request, replay)
    form = PatientForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        patient, created = register_patient(form=form, actor=request.user)
        if created:
            messages.success(request, f"Patient {patient.patient_number} registered successfully.")
        else:
            messages.info(request, f"Patient {patient.patient_number} was already registered from this form.")
        return form_saved_response(request, patient)
    return render_dashboard_form(request, "patients/form.html", {"form": form, "page_title": "Register patient", "modal_size": "lg", "duplicate_candidates": getattr(form, "duplicate_candidates", [])})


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
    prescription_issues = EyeglassPrescriptionIssue.objects.none()
    if can_view_prescriptions:
        prescription_issues = (
            EyeglassPrescriptionIssue.objects.filter(prescription__patient=patient)
            .select_related("prescription", "prescription__examination", "issued_by")
            .order_by("-issued_at")[:20]
        )
    optical_orders = []
    collection_records = []
    can_view_optical = request.user.has_perm("optical.view_opticalorder")
    if can_view_optical:
        from optical.models import CollectionRecord, OpticalOrder
        optical_orders = (
            OpticalOrder.objects.filter(patient=patient)
            .select_related("prescription", "assigned_optician")
            .prefetch_related("items__frame", "items__lens_product")
            .order_by("-order_date", "-created_at")[:20]
        )
        if request.user.has_perm("optical.view_collectionrecord"):
            collection_records = (
                CollectionRecord.objects.filter(patient=patient)
                .select_related("order", "handed_over_by")
                .prefetch_related("lines", "date_corrections__corrected_by")
                .order_by("-collected_at", "-pk")[:30]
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
        "prescription_issues": prescription_issues,
        "follow_ups": follow_ups,
        "can_view_clinical_history": can_view_clinical_history,
        "can_view_prescriptions": can_view_prescriptions,
        "can_view_optical": can_view_optical,
        "optical_orders": optical_orders,
        "collection_records": collection_records,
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
        return form_saved_response(request, patient)
    return render_dashboard_form(request, "patients/form.html", {"form": form, "page_title": "Update patient", "modal_size": "lg", "patient": patient, "duplicate_candidates": getattr(form, "duplicate_candidates", [])})


@clinic_permission_required("patients.change_patientmedicalhistory")
def medical_history_update(request, pk):
    patient = get_object_or_404(Patient, pk=pk)
    history = PatientMedicalHistory.objects.filter(patient=patient).first()
    if history is None:
        history = PatientMedicalHistory(patient=patient)
    form = PatientMedicalHistoryForm(request.POST or None, instance=history)
    if request.method == "POST" and form.is_valid():
        history = form.save()
        log_event(actor=request.user, action="patient.medical_history_updated", resource=history)
        messages.success(request, "Medical history updated.")
        return form_saved_response(request, f"{patient.get_absolute_url()}?tab=overview")
    return render_dashboard_form(request, "shared/form.html", {"form": form, "page_title": f"Medical history · {patient.full_name}", "submit_label": "Save medical history", "section_description": "Clinical staff only. Record the patient's relevant medical background."})
