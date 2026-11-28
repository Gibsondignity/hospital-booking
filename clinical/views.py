"""Secure clinical worklist, consultation workspace, detail, and print views."""

from datetime import timedelta

from django import forms as django_forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_GET, require_POST

from accounts.models import StaffRole
from clinic.auth import clinic_permission_required
from clinic.models import ClinicConfiguration
from clinic.services import log_event
from dashboard.modal import form_saved_response, is_modal_request, render_dashboard_form
from visits.models import Visit

from .forms import (
    AssessmentForm,
    DiagnosisForm,
    ExaminationAmendmentForm,
    EyeFindingForm,
    FollowUpForm,
    HistoryForm,
    MeasurementForm,
    PatientSummaryReleaseForm,
    PrescriptionForm,
    RefractionForm,
    VisualAcuityForm,
)
from .models import (
    ClinicalAmendment,
    ClinicalExamination,
    Diagnosis,
    EyeglassPrescription,
    EyeglassPrescriptionIssue,
    EyeFinding,
    ExaminationDiagnosis,
    FollowUpRecommendation,
    PatientExaminationSummary,
    Refraction,
)
from .services import (
    amend_finalized_examination,
    complete_visit,
    copy_final_refraction_to_prescription,
    create_follow_up_appointment,
    finalize_examination,
    finalize_prescription as issue_prescription,
    get_or_create_related,
    get_previous_prescription,
    prepare_preconsultation,
    release_patient_summary,
    save_draft,
    start_consultation,
)


FULL_EDIT_SECTIONS = {
    "history",
    "visual_acuity",
    "refraction_objective",
    "refraction_subjective",
    "measurements",
    "findings_od",
    "findings_os",
    "diagnosis_add",
    "diagnosis_remove",
    "diagnosis_primary",
    "assessment",
    "prescription",
    "copy_final_refraction",
    "follow_up",
    "draft",
    "finalize",
    "create_follow_up_appointment",
}
LIMITED_EDIT_SECTIONS = {"visual_acuity", "measurements"}


def _clinical_practitioners():
    return get_user_model().objects.filter(
        role__in=[StaffRole.OPTOMETRIST, StaffRole.OPHTHALMOLOGIST], is_active=True
    ).order_by("first_name", "last_name", "username")


def _filter_date_range(queryset, request, field):
    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()
    if parse_date(date_from):
        queryset = queryset.filter(**{f"{field}__date__gte": date_from})
    if parse_date(date_to):
        queryset = queryset.filter(**{f"{field}__date__lte": date_to})
    return queryset, date_from, date_to


def _pagination_query(request):
    params = request.GET.copy()
    params.pop("page", None)
    return params.urlencode()


def _require_clinical_register(user, permission="clinical.view_clinicalexamination"):
    if not user.has_perm(permission):
        raise PermissionDenied


def _can_view_prescription_register(user):
    return user.has_perm("clinical.view_eyeglassprescription") or user.has_perm(
        "clinical.view_finalized_prescription"
    )


@login_required
def consultation_list(request):
    _require_clinical_register(request.user)
    visits = Visit.objects.select_related(
        "patient", "practitioner", "clinical_examination", "clinical_examination__practitioner"
    ).exclude(status=Visit.Status.CANCELLED)
    if not request.user.is_clinic_administrator:
        visits = visits.filter(
            Q(practitioner=request.user)
            | Q(clinical_examination__practitioner=request.user)
            | Q(status=Visit.Status.WAITING, practitioner__isnull=True)
        )
    query = request.GET.get("q", "").strip()
    status = request.GET.get("status", "").strip()
    practitioner = request.GET.get("practitioner", "").strip()
    if query:
        visits = visits.filter(
            Q(visit_number__icontains=query)
            | Q(patient__patient_number__icontains=query)
            | Q(patient__first_name__icontains=query)
            | Q(patient__last_name__icontains=query)
        )
    if status == "waiting":
        visits = visits.filter(status=Visit.Status.WAITING)
    elif status in ClinicalExamination.Status.values:
        visits = visits.filter(clinical_examination__status=status)
    if practitioner.isdigit():
        visits = visits.filter(
            Q(practitioner_id=practitioner) | Q(clinical_examination__practitioner_id=practitioner)
        )
    visits, date_from, date_to = _filter_date_range(visits, request, "checked_in_at")
    page = Paginator(visits.order_by("-checked_in_at"), 20).get_page(request.GET.get("page"))
    return render(request, "clinical/consultation_list.html", {
        "page_obj": page, "query": query, "selected_status": status,
        "selected_practitioner": practitioner, "date_from": date_from, "date_to": date_to,
        "practitioners": _clinical_practitioners(), "examination_statuses": ClinicalExamination.Status.choices,
        "pagination_query": _pagination_query(request),
    })


@login_required
def examination_list(request):
    _require_clinical_register(request.user)
    examinations = ClinicalExamination.objects.select_related("patient", "visit", "practitioner").prefetch_related(
        "diagnoses__diagnosis"
    )
    if not request.user.is_clinic_administrator:
        examinations = examinations.filter(
            Q(status=ClinicalExamination.Status.FINALIZED) | Q(practitioner=request.user)
        )
    query = request.GET.get("q", "").strip()
    status = request.GET.get("status", "").strip()
    practitioner = request.GET.get("practitioner", "").strip()
    if query:
        examinations = examinations.filter(
            Q(visit__visit_number__icontains=query) | Q(patient__patient_number__icontains=query)
            | Q(patient__first_name__icontains=query) | Q(patient__last_name__icontains=query)
            | Q(diagnoses__diagnosis__name__icontains=query)
        ).distinct()
    if status in ClinicalExamination.Status.values:
        examinations = examinations.filter(status=status)
    if practitioner.isdigit():
        examinations = examinations.filter(practitioner_id=practitioner)
    examinations, date_from, date_to = _filter_date_range(examinations, request, "examined_at")
    page = Paginator(examinations.order_by("-examined_at"), 20).get_page(request.GET.get("page"))
    return render(request, "clinical/examination_list.html", {
        "page_obj": page, "query": query, "selected_status": status,
        "selected_practitioner": practitioner, "date_from": date_from, "date_to": date_to,
        "practitioners": _clinical_practitioners(), "status_choices": ClinicalExamination.Status.choices,
        "pagination_query": _pagination_query(request),
    })


@login_required
def prescription_list(request):
    if not _can_view_prescription_register(request.user):
        raise PermissionDenied
    prescriptions = EyeglassPrescription.objects.select_related(
        "patient", "visit", "examination", "prescriber"
    ).prefetch_related("optical_orders", "issues")
    if not request.user.has_perm("clinical.view_eyeglassprescription"):
        prescriptions = prescriptions.filter(
            issues__isnull=False,
        )
    elif not request.user.is_clinic_administrator:
        prescriptions = prescriptions.filter(
            Q(examination__status=ClinicalExamination.Status.FINALIZED) | Q(prescriber=request.user)
        )
    query = request.GET.get("q", "").strip()
    status = request.GET.get("status", "").strip()
    prescriber = request.GET.get("practitioner", "").strip()
    if query:
        prescriptions = prescriptions.filter(
            Q(prescription_number__icontains=query) | Q(patient__patient_number__icontains=query)
            | Q(patient__first_name__icontains=query) | Q(patient__last_name__icontains=query)
        )
    if status in EyeglassPrescription.Status.values:
        prescriptions = prescriptions.filter(status=status)
    if prescriber.isdigit():
        prescriptions = prescriptions.filter(prescriber_id=prescriber)
    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()
    if parse_date(date_from):
        prescriptions = prescriptions.filter(issue_date__gte=date_from)
    if parse_date(date_to):
        prescriptions = prescriptions.filter(issue_date__lte=date_to)
    page = Paginator(prescriptions.distinct(), 20).get_page(request.GET.get("page"))
    return render(request, "clinical/prescription_list.html", {
        "page_obj": page, "query": query, "selected_status": status,
        "selected_practitioner": prescriber, "date_from": date_from, "date_to": date_to,
        "practitioners": _clinical_practitioners(), "status_choices": EyeglassPrescription.Status.choices,
        "pagination_query": _pagination_query(request),
    })


@login_required
def prescription_detail(request, pk):
    if not _can_view_prescription_register(request.user):
        raise PermissionDenied
    prescriptions = EyeglassPrescription.objects.select_related(
        "patient", "visit", "examination", "prescriber"
    ).prefetch_related("optical_orders", "issues")
    if not request.user.has_perm("clinical.view_eyeglassprescription"):
        prescriptions = prescriptions.filter(
            issues__isnull=False,
        )
    elif not request.user.is_clinic_administrator:
        prescriptions = prescriptions.filter(
            Q(examination__status=ClinicalExamination.Status.FINALIZED) | Q(prescriber=request.user)
        )
    prescription = get_object_or_404(prescriptions.distinct(), pk=pk)
    issue = prescription.issues.order_by("-version").first() if not request.user.has_perm("clinical.view_eyeglassprescription") else None
    return render(request, "clinical/prescription_detail.html", {"prescription": prescription, "issue": issue})


@login_required
def follow_up_list(request):
    _require_clinical_register(request.user, "clinical.view_followuprecommendation")
    follow_ups = FollowUpRecommendation.objects.select_related(
        "patient", "examination", "examination__visit", "examination__practitioner"
    ).filter(required=True)
    if not request.user.is_clinic_administrator:
        follow_ups = follow_ups.filter(examination__practitioner=request.user)
    query = request.GET.get("q", "").strip()
    due = request.GET.get("due", "").strip()
    practitioner = request.GET.get("practitioner", "").strip()
    today = timezone.localdate()
    if query:
        follow_ups = follow_ups.filter(
            Q(patient__patient_number__icontains=query) | Q(patient__first_name__icontains=query)
            | Q(patient__last_name__icontains=query) | Q(reason__icontains=query)
        )
    if due == "overdue":
        follow_ups = follow_ups.filter(completed_at__isnull=True, due_date__lt=today)
    elif due == "today":
        follow_ups = follow_ups.filter(completed_at__isnull=True, due_date=today)
    elif due == "soon":
        follow_ups = follow_ups.filter(completed_at__isnull=True, due_date__gt=today, due_date__lte=today + timedelta(days=30))
    elif due == "upcoming":
        follow_ups = follow_ups.filter(completed_at__isnull=True, due_date__gt=today + timedelta(days=30))
    elif due == "completed":
        follow_ups = follow_ups.filter(completed_at__isnull=False)
    if practitioner.isdigit():
        follow_ups = follow_ups.filter(examination__practitioner_id=practitioner)
    page = Paginator(follow_ups.order_by("due_date"), 20).get_page(request.GET.get("page"))
    return render(request, "clinical/follow_up_list.html", {
        "page_obj": page, "query": query, "selected_due": due,
        "selected_practitioner": practitioner, "practitioners": _clinical_practitioners(), "today": today,
        "pagination_query": _pagination_query(request),
    })


def _owns_examination(user, examination):
    return user.is_clinic_administrator or examination.practitioner_id == user.pk


def _can_view_examination(user, examination):
    if not user.has_perm("clinical.view_clinicalexamination"):
        return False
    return examination.status == ClinicalExamination.Status.FINALIZED or _owns_examination(user, examination)


def _can_edit_examination(user, examination):
    return (
        examination.status != ClinicalExamination.Status.FINALIZED
        and user.has_perm("clinical.change_clinicalexamination")
        and _owns_examination(user, examination)
    )


def _patient_context(patient, user):
    history = None
    if user.has_perm("patients.view_sensitive_history"):
        history = getattr(patient, "medical_history", None)
    return {"history": history}


def _examination_context(examination):
    return {
        "va": getattr(examination, "visual_acuity", None),
        "measurements": getattr(examination, "measurements", None),
        "findings_od": examination.eye_findings.filter(eye=EyeFinding.Eye.OD).first(),
        "findings_os": examination.eye_findings.filter(eye=EyeFinding.Eye.OS).first(),
        "refraction_objective": examination.refractions.filter(stage=Refraction.Stage.OBJECTIVE).first(),
        "refraction_subjective": examination.refractions.filter(stage=Refraction.Stage.SUBJECTIVE).first(),
        "follow_up": getattr(examination, "follow_up", None),
        "prescription": getattr(examination, "eyeglass_prescription", None),
        "previous_prescription": get_previous_prescription(examination.patient, examination),
        "diagnoses": examination.diagnoses.select_related("diagnosis").order_by("-is_primary", "diagnosis__name"),
    }


def _set_in_progress(examination, user):
    if examination.status == ClinicalExamination.Status.DRAFT:
        examination.status = ClinicalExamination.Status.IN_PROGRESS
    examination.updated_by = user
    examination.save(update_fields=["status", "updated_by", "updated_at"])


def _form_error_messages(form):
    errors = []
    for field, field_errors in form.errors.items():
        label = form.fields[field].label if field in form.fields else "Form"
        errors.extend(f"{label}: {error}" for error in field_errors)
    return errors


def _section_summary(instance, form):
    """Return the saved values for a clinical section in a compact read view."""
    if instance is None or instance.pk is None:
        return []
    values = []
    for name, field in form.fields.items():
        if not hasattr(instance, name):
            continue
        value = getattr(instance, name)
        if isinstance(field, django_forms.BooleanField):
            display_value = "Yes" if value else "No"
        elif value in (None, ""):
            continue
        else:
            display_method = getattr(instance, f"get_{name}_display", None)
            display_value = display_method() if callable(display_method) else value
        values.append({"label": field.label or name.replace("_", " ").title(), "value": display_value})
    return values


@login_required
def practitioner_worklist(request):
    if not request.user.is_clinician:
        raise PermissionDenied
    today = timezone.localdate()
    waiting = (
        Visit.objects.select_related("patient", "practitioner", "appointment", "clinical_examination")
        .filter(status=Visit.Status.WAITING, checked_in_at__date=today)
        .filter(Q(practitioner=request.user) | Q(practitioner__isnull=True))
        .order_by("checked_in_at")
    )
    active = (
        Visit.objects.select_related("patient", "appointment", "clinical_examination")
        .filter(status=Visit.Status.IN_CONSULTATION, practitioner=request.user)
        .order_by("consultation_started_at")
    )
    drafts = (
        ClinicalExamination.objects.select_related("patient", "visit")
        .filter(practitioner=request.user, status__in=[ClinicalExamination.Status.DRAFT, ClinicalExamination.Status.IN_PROGRESS])
        .order_by("-updated_at")
    )
    completed_today = ClinicalExamination.objects.filter(
        practitioner=request.user,
        finalized_at__date=today,
        status=ClinicalExamination.Status.FINALIZED,
    ).count()
    follow_ups = (
        FollowUpRecommendation.objects.pending()
        .filter(examination__practitioner=request.user, due_date__lte=today + timedelta(days=30))
        .select_related("patient", "examination")
        .order_by("due_date")[:10]
    )
    expiring_prescriptions = (
        EyeglassPrescription.objects.expiring_soon(days=30)
        .filter(prescriber=request.user)
        .select_related("patient")
        .order_by("valid_until")[:10]
    )
    return render(
        request,
        "clinical/practitioner_worklist.html",
        {
            "waiting": waiting,
            "active_consultations": active,
            "drafts": drafts,
            "completed_today": completed_today,
            "follow_ups": follow_ups,
            "expiring_prescriptions": expiring_prescriptions,
            "today": today,
        },
    )


@clinic_permission_required("clinical.add_clinicalexamination")
@require_POST
def consultation_start(request, visit_pk):
    visit = get_object_or_404(
        Visit.objects.select_related("patient", "appointment", "practitioner"),
        pk=visit_pk,
    )
    try:
        start_consultation(visit, request.user)
    except ValidationError as exc:
        messages.error(request, exc.messages[0] if hasattr(exc, "messages") else str(exc))
        return redirect("visits:queue")
    messages.success(request, f"Consultation ready for {visit.patient.full_name}.")
    return redirect("clinical:consultation", visit_pk=visit.pk)


@clinic_permission_required("clinical.record_preconsult_observations")
@require_POST
def preconsultation_start(request, visit_pk):
    visit = get_object_or_404(Visit.objects.select_related("patient", "practitioner"), pk=visit_pk)
    try:
        prepare_preconsultation(visit, request.user)
    except ValidationError as exc:
        messages.error(request, exc.messages[0] if hasattr(exc, "messages") else str(exc))
        return redirect("visits:queue")
    return redirect("clinical:consultation", visit_pk=visit.pk)


@login_required
def consultation_workspace(request, visit_pk):
    visit = get_object_or_404(
        Visit.objects.select_related("patient", "appointment", "practitioner"),
        pk=visit_pk,
    )
    examination = get_object_or_404(
        ClinicalExamination.objects.select_related("patient", "visit", "practitioner"),
        visit=visit,
    )
    full_access = _can_view_examination(request.user, examination)
    limited_access = (
        request.user.has_perm("clinical.record_preconsult_observations")
        and examination.status != ClinicalExamination.Status.FINALIZED
        and visit.status in {Visit.Status.WAITING, Visit.Status.IN_CONSULTATION}
    )
    if not full_access and not limited_access:
        raise PermissionDenied
    if examination.status == ClinicalExamination.Status.FINALIZED:
        return redirect("clinical:examination_detail", pk=examination.pk)

    related = get_or_create_related(examination)
    ctx = _examination_context(examination)
    can_edit = _can_edit_examination(request.user, examination)
    limited_mode = limited_access and not full_access
    can_finalize = can_edit and request.user.has_perm("clinical.finalize_examination")
    editable_sections = set(LIMITED_EDIT_SECTIONS if limited_mode else FULL_EDIT_SECTIONS)
    if not can_edit and not limited_mode:
        editable_sections.clear()
    modal_section = request.GET.get("edit", "")
    editable_form_sections = {
        "history", "visual_acuity", "refraction_objective", "refraction_subjective",
        "measurements", "findings_od", "findings_os", "diagnosis_add", "assessment",
        "prescription", "follow_up",
    }
    if modal_section and (modal_section not in editable_form_sections or modal_section not in editable_sections):
        raise PermissionDenied

    prescription_instance = ctx["prescription"]
    prescription_initial = None
    if prescription_instance is None:
        prescription_instance = EyeglassPrescription(
            examination=examination,
            patient=examination.patient,
            visit=examination.visit,
            prescriber=request.user if request.user.is_clinician else examination.practitioner,
        )
        clinic = ClinicConfiguration.active()
        validity_days = clinic.default_prescription_validity_days if clinic else 365
        prescription_initial = {
            "issue_date": timezone.localdate(),
            "valid_until": timezone.localdate() + timedelta(days=validity_days),
        }
    follow_up_instance = ctx["follow_up"] or FollowUpRecommendation(
        examination=examination,
        patient=examination.patient,
    )

    forms = {
        "history_form": HistoryForm(instance=examination),
        "visual_acuity_form": VisualAcuityForm(instance=related["visual_acuity"]),
        "refraction_objective_form": RefractionForm(instance=ctx["refraction_objective"]),
        "refraction_subjective_form": RefractionForm(instance=ctx["refraction_subjective"]),
        "measurements_form": MeasurementForm(instance=related["measurements"]),
        "findings_od_form": EyeFindingForm(instance=ctx["findings_od"]),
        "findings_os_form": EyeFindingForm(instance=ctx["findings_os"]),
        "assessment_form": AssessmentForm(instance=examination),
        "prescription_form": PrescriptionForm(instance=prescription_instance, initial=prescription_initial),
        "follow_up_form": FollowUpForm(instance=follow_up_instance),
        "diagnosis_form": DiagnosisForm(),
    }
    active_section = (
        request.POST.get("section", "history")
        if request.method == "POST"
        else request.GET.get("edit") or request.GET.get("section", "history")
    )
    form_errors = []

    if request.method == "POST":
        section = request.POST.get("section", "")
        if section in editable_form_sections:
            modal_section = section
        allowed_sections = LIMITED_EDIT_SECTIONS if limited_mode else FULL_EDIT_SECTIONS
        if section not in allowed_sections or (not limited_mode and not can_edit and section != "finalize"):
            messages.error(request, "This action is not permitted.")
            return redirect("clinical:consultation", visit_pk=visit.pk)

        model_form_specs = {
            "history": ("history_form", HistoryForm, examination),
            "visual_acuity": ("visual_acuity_form", VisualAcuityForm, related["visual_acuity"]),
            "refraction_objective": ("refraction_objective_form", RefractionForm, ctx["refraction_objective"]),
            "refraction_subjective": ("refraction_subjective_form", RefractionForm, ctx["refraction_subjective"]),
            "measurements": ("measurements_form", MeasurementForm, related["measurements"]),
            "findings_od": ("findings_od_form", EyeFindingForm, ctx["findings_od"]),
            "findings_os": ("findings_os_form", EyeFindingForm, ctx["findings_os"]),
            "assessment": ("assessment_form", AssessmentForm, examination),
            "prescription": ("prescription_form", PrescriptionForm, prescription_instance),
            "follow_up": ("follow_up_form", FollowUpForm, follow_up_instance),
        }
        if section in model_form_specs:
            form_key, form_class, instance = model_form_specs[section]
            old_referral_required = (
                ClinicalExamination.objects.filter(pk=examination.pk)
                .values_list("referral_required", flat=True)
                .get()
                if section == "assessment"
                else False
            )
            bound_form = form_class(request.POST, instance=instance)
            forms[form_key] = bound_form
            if bound_form.is_valid():
                was_new = instance.pk is None
                saved = bound_form.save(commit=False)
                if section in {"history", "assessment"}:
                    saved.updated_by = request.user
                saved.save()
                if limited_mode:
                    action_label = "preconsultation.observations_saved"
                else:
                    _set_in_progress(examination, request.user)
                    action_label = "examination.section_saved"
                log_event(
                    actor=request.user,
                    action=action_label,
                    resource=examination,
                    metadata={"visit_number": visit.visit_number, "section": section},
                )
                if section == "history" and examination.chief_complaint and visit.chief_complaint != examination.chief_complaint:
                    visit.chief_complaint = examination.chief_complaint
                    visit.save(update_fields=["chief_complaint", "updated_at"])
                if section == "prescription":
                    log_event(
                        actor=request.user,
                        action="prescription.created" if was_new else "prescription.updated",
                        resource=saved,
                        metadata={"visit_number": visit.visit_number},
                    )
                if section == "follow_up" and saved.required:
                    log_event(
                        actor=request.user,
                        action="follow_up.created" if was_new else "follow_up.updated",
                        resource=saved,
                        metadata={"visit_number": visit.visit_number, "due_date": str(saved.due_date)},
                    )
                if section == "assessment" and saved.referral_required:
                    log_event(
                        actor=request.user,
                        action="referral.created" if not old_referral_required else "referral.updated",
                        resource=examination,
                        metadata={"visit_number": visit.visit_number, "urgency": saved.referral_urgency},
                    )
                messages.success(request, "Clinical section saved.")
                next_section = {
                    "refraction_objective": "refraction", "refraction_subjective": "refraction",
                    "findings_od": "findings", "findings_os": "findings",
                }.get(section, section)
                return form_saved_response(request, f"{request.path}?section={next_section}")
            form_errors = _form_error_messages(bound_form)

        elif section == "copy_final_refraction":
            try:
                copy_final_refraction_to_prescription(examination, request.user)
            except ValidationError as exc:
                messages.error(request, "; ".join(exc.messages))
                return redirect(f"{request.path}?section=prescription")
            messages.success(request, "Final refraction copied to the draft. Review each value before issue.")
            return redirect(f"{request.path}?edit=prescription")

        elif section == "diagnosis_add":
            active_section = "diagnosis"
            form = DiagnosisForm(request.POST)
            forms["diagnosis_form"] = form
            if form.is_valid():
                diagnosis = form.cleaned_data["diagnosis"]
                custom_name = form.cleaned_data["custom_name"].strip()
                if custom_name:
                    diagnosis = Diagnosis.objects.filter(name__iexact=custom_name).first()
                    if diagnosis is None:
                        diagnosis = Diagnosis.objects.create(name=custom_name)
                    elif not diagnosis.is_active:
                        form.add_error("custom_name", "This diagnosis exists but is inactive. Ask an administrator to reactivate it.")
                        form_errors = _form_error_messages(form)
                        diagnosis = None
                try:
                    if diagnosis is None:
                        raise ValidationError("Select an active diagnosis.")
                    with transaction.atomic():
                        if form.cleaned_data["is_primary"]:
                            examination.diagnoses.update(is_primary=False)
                        entry = ExaminationDiagnosis.objects.create(
                            examination=examination,
                            diagnosis=diagnosis,
                            is_primary=form.cleaned_data["is_primary"],
                            notes=form.cleaned_data["notes"],
                            created_by=request.user,
                        )
                except (IntegrityError, ValidationError):
                    form.add_error("diagnosis", "This diagnosis is already recorded for the examination.")
                    form_errors = _form_error_messages(form)
                else:
                    _set_in_progress(examination, request.user)
                    log_event(
                        actor=request.user,
                        action="diagnosis.recorded",
                        resource=entry,
                        metadata={"visit_number": visit.visit_number, "primary": entry.is_primary},
                    )
                    return form_saved_response(request, f"{request.path}?section=diagnosis")
            else:
                form_errors = _form_error_messages(form)

        elif section in {"diagnosis_remove", "diagnosis_primary"}:
            active_section = "diagnosis"
            entry = get_object_or_404(ExaminationDiagnosis, pk=request.POST.get("diagnosis_id"), examination=examination)
            if section == "diagnosis_remove":
                entry.delete()
                action = "diagnosis.removed"
            else:
                with transaction.atomic():
                    examination.diagnoses.update(is_primary=False)
                    entry.is_primary = True
                    entry.save(update_fields=["is_primary"])
                action = "diagnosis.primary_changed"
            _set_in_progress(examination, request.user)
            log_event(actor=request.user, action=action, resource=examination, metadata={"visit_number": visit.visit_number})
            return redirect(f"{request.path}?section=diagnosis")

        elif section == "draft":
            try:
                save_draft(examination, request.user)
                messages.success(request, "Draft saved. The visit remains in consultation.")
            except ValidationError as exc:
                messages.error(request, "; ".join(exc.messages))
            return redirect(f"{request.path}?section=review")

        elif section == "finalize" and can_finalize:
            try:
                finalize_examination(examination, request.user)
                messages.success(request, "Examination finalized and locked against ordinary editing.")
                return redirect("clinical:examination_detail", pk=examination.pk)
            except ValidationError as exc:
                form_errors = exc.messages
                active_section = "review"

        elif section == "create_follow_up_appointment":
            try:
                if ctx["follow_up"] is None:
                    raise ValidationError("Save a required follow-up before creating an appointment.")
                create_follow_up_appointment(ctx["follow_up"], request.user)
                messages.success(request, "Follow-up appointment created.")
            except ValidationError as exc:
                messages.error(request, "; ".join(exc.messages))
            return redirect(f"{request.path}?section=follow_up")

    if request.method == "GET" and request.GET.get("section"):
        active_section = request.GET["section"]
    if limited_mode and active_section not in LIMITED_EDIT_SECTIONS:
        active_section = "visual_acuity"
    active_tab = {
        "refraction_objective": "refraction",
        "refraction_subjective": "refraction",
        "findings_od": "findings",
        "findings_os": "findings",
        "diagnosis_add": "diagnosis",
        "diagnosis_remove": "diagnosis",
        "diagnosis_primary": "diagnosis",
        "create_follow_up_appointment": "follow_up",
        "finalize": "review",
        "draft": "review",
    }.get(active_section, active_section)
    ctx.update(forms)
    section_summaries = {
        "history": _section_summary(examination, forms["history_form"]),
        "visual_acuity": _section_summary(related["visual_acuity"], forms["visual_acuity_form"]),
        "refraction_objective": _section_summary(ctx["refraction_objective"], forms["refraction_objective_form"]),
        "refraction_subjective": _section_summary(ctx["refraction_subjective"], forms["refraction_subjective_form"]),
        "measurements": _section_summary(related["measurements"], forms["measurements_form"]),
        "findings_od": _section_summary(ctx["findings_od"], forms["findings_od_form"]),
        "findings_os": _section_summary(ctx["findings_os"], forms["findings_os_form"]),
        "assessment": _section_summary(examination, forms["assessment_form"]),
        "prescription": _section_summary(ctx["prescription"], forms["prescription_form"]),
        "follow_up": _section_summary(ctx["follow_up"], forms["follow_up_form"]),
    }
    ctx.update(
        {
            "visit": visit,
            "examination": examination,
            "patient": visit.patient,
            "can_edit": can_edit,
            "can_edit_observations": can_edit or limited_mode,
            "can_finalize": can_finalize,
            "limited_mode": limited_mode,
            "active_tab": active_tab,
            "form_errors": form_errors,
            "modal_section": modal_section,
            "editable_sections": editable_sections,
            "section_summaries": section_summaries,
            "page_title": (
                "Edit " + {
                    "history": "complaint & history", "visual_acuity": "visual acuity",
                    "refraction_objective": "objective refraction", "refraction_subjective": "final refraction",
                    "measurements": "measurements & IOP", "findings_od": "OD eye findings",
                    "findings_os": "OS eye findings", "diagnosis_add": "diagnosis",
                    "assessment": "assessment & clinical notes", "prescription": "eyeglass prescription",
                    "follow_up": "follow-up recommendation",
                }.get(modal_section, "clinical section")
                if modal_section and is_modal_request(request)
                else "Clinical consultation"
            ),
            "patient_context": _patient_context(visit.patient, request.user),
        }
    )
    if modal_section:
        ctx["modal_size"] = "lg"
    return render_dashboard_form(request, "clinical/consultation_workspace.html", ctx)


@login_required
def examination_detail(request, pk):
    examination = get_object_or_404(
        ClinicalExamination.objects.select_related(
            "patient", "visit", "visit__appointment", "practitioner", "created_by", "updated_by", "finalized_by"
        ),
        pk=pk,
    )
    if not _can_view_examination(request.user, examination):
        raise PermissionDenied
    ctx = _examination_context(examination)
    latest_summary = examination.patient_summaries.order_by("-version").first()
    ctx.update(
        {
            "examination": examination,
            "patient": examination.patient,
            "visit": examination.visit,
            "can_amend": request.user.has_perm("clinical.amend_finalized_examination") and examination.status == ClinicalExamination.Status.FINALIZED,
            "can_complete": (
                examination.status == ClinicalExamination.Status.FINALIZED
                and examination.visit.status == Visit.Status.IN_CONSULTATION
                and request.user.has_perm("visits.change_visit")
                and _owns_examination(request.user, examination)
            ),
            "can_finalize_prescription": (
                examination.status == ClinicalExamination.Status.FINALIZED
                and ctx["prescription"] is not None
                and ctx["prescription"].status == EyeglassPrescription.Status.DRAFT
                and request.user.has_perm("clinical.finalize_prescription")
                and request.user.is_clinician
                and examination.practitioner_id == request.user.pk
                and ctx["prescription"].prescriber_id == request.user.pk
            ),
            "can_release_patient_summary": (
                examination.status == ClinicalExamination.Status.FINALIZED
                and request.user.has_perm("clinical.release_patient_summary")
                and request.user.is_clinician
                and examination.practitioner_id == request.user.pk
            ),
            "can_view_patient_summary": request.user.has_perm("clinical.view_patient_summary"),
            "latest_patient_summary": latest_summary,
            "prescription_issues": (ctx["prescription"].issues.select_related("amendment", "issued_by") if ctx["prescription"] else []),
            "summary_release_form": PatientSummaryReleaseForm(),
            "amendment_form": ExaminationAmendmentForm(),
        }
    )
    return render(request, "clinical/examination_detail.html", ctx)


@clinic_permission_required("clinical.amend_finalized_examination")
@require_POST
def examination_amend(request, pk):
    examination = get_object_or_404(ClinicalExamination, pk=pk)
    form = ExaminationAmendmentForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Enter a correction reason of at least five characters.")
        return redirect("clinical:examination_detail", pk=pk)
    try:
        amend_finalized_examination(examination, request.user, reason=form.cleaned_data["reason"])
        messages.success(request, "Examination reopened. The correction reason and author were recorded.")
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
        return redirect("clinical:examination_detail", pk=pk)
    return redirect("clinical:consultation", visit_pk=examination.visit.pk)


@clinic_permission_required("clinical.finalize_prescription")
@require_POST
def prescription_finalize(request, pk):
    prescription = get_object_or_404(EyeglassPrescription.objects.select_related("examination"), pk=pk)
    try:
        issue = issue_prescription(prescription, request.user)
        messages.success(request, f"Prescription {prescription.prescription_number} version {issue.version} issued.")
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
    return redirect("clinical:examination_detail", pk=prescription.examination_id)


@clinic_permission_required("clinical.release_patient_summary")
@require_POST
def patient_summary_release(request, pk):
    examination = get_object_or_404(ClinicalExamination, pk=pk)
    form = PatientSummaryReleaseForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Correct the patient summary fields and try again.")
        return redirect("clinical:examination_detail", pk=pk)
    try:
        summary = release_patient_summary(examination, request.user, **form.cleaned_data)
        messages.success(request, f"Patient-facing summary version {summary.version} released.")
        return redirect("clinical:patient_summary", pk=pk)
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
        return redirect("clinical:examination_detail", pk=pk)


@clinic_permission_required("clinical.view_patient_summary")
def patient_summary(request, pk):
    examination = get_object_or_404(
        ClinicalExamination.objects.select_related("patient", "visit", "practitioner"), pk=pk
    )
    versions = examination.patient_summaries.all()
    version = request.GET.get("version", "").strip()
    if version.isdigit():
        summary = get_object_or_404(versions, version=int(version))
    else:
        summary = get_object_or_404(versions.order_by("-version"))
    return render(request, "clinical/patient_summary.html", {
        "examination": examination,
        "summary": summary,
        "clinic": ClinicConfiguration.active(),
    })


@clinic_permission_required("visits.change_visit")
@require_POST
def visit_complete(request, visit_pk):
    visit = get_object_or_404(Visit, pk=visit_pk)
    try:
        complete_visit(visit, request.user)
        messages.success(request, f"Visit {visit.visit_number} completed.")
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
        examination = getattr(visit, "clinical_examination", None)
        if examination:
            return redirect("clinical:examination_detail", pk=examination.pk)
    return redirect("visits:queue")


@clinic_permission_required("clinical.view_finalized_prescription")
def prescription_print(request, pk):
    issues = EyeglassPrescriptionIssue.objects.select_related("prescription", "prescription__patient", "prescription__examination")
    version = request.GET.get("version", "").strip()
    if version.isdigit():
        issue = get_object_or_404(issues, prescription_id=pk, version=int(version))
    else:
        issue = get_object_or_404(issues.filter(prescription_id=pk).order_by("-version"))
    return render(
        request,
        "clinical/prescription_print.html",
        {
            "issue": issue,
            "snapshot": issue.snapshot,
        },
    )


@clinic_permission_required("clinical.view_diagnosis")
@require_GET
def ajax_diagnoses(request):
    query = request.GET.get("q", "").strip()
    results = []
    if query:
        results = list(Diagnosis.objects.filter(name__icontains=query, is_active=True).values("id", "name")[:20])
    return JsonResponse({"results": results})
