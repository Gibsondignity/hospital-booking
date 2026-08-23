"""Clinical consultation views: workspace, detail, amendment, and print."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from clinic.auth import clinic_permission_required
from clinic.services import log_event

from .forms import (
    AssessmentForm,
    DiagnosisForm,
    ExaminationDiagnosisFormSet,
    EyeFindingForm,
    FollowUpForm,
    HistoryForm,
    MeasurementForm,
    PrescriptionForm,
    RefractionForm,
    VisualAcuityForm,
)
from .models import (
    ClinicalExamination,
    Diagnosis,
    EyeglassPrescription,
    EyeFinding,
    ExaminationDiagnosis,
    Refraction,
    VisualAcuity,
)
from .services import (
    amend_finalized_examination,
    complete_visit,
    create_follow_up_appointment,
    finalize_examination,
    get_or_create_examination,
    get_or_create_related,
    get_previous_prescription,
    save_draft,
    start_consultation,
)
from visits.models import Visit


def _can_edit_examination(examination, user):
    if examination.status == ClinicalExamination.Status.FINALIZED:
        return user.has_perm("clinical.amend_finalized_examination")
    return user.has_perm("clinical.change_clinicalexamination")


def _patient_context(patient, user):
    history = None
    if user.has_perm("patients.view_sensitive_history"):
        history = getattr(patient, "medical_history", None)
    latest_prescription = (
        EyeglassPrescription.objects.filter(patient=patient, status=EyeglassPrescription.Status.ACTIVE)
        .order_by("-issue_date")
        .first()
    )
    return {
        "history": history,
        "latest_prescription": latest_prescription,
    }


def _examination_context(examination):
    exam = examination
    ctx = {
        "va": getattr(exam, "visual_acuity", None),
        "measurements": getattr(exam, "measurements", None),
        "findings_od": exam.eye_findings.filter(eye=EyeFinding.Eye.OD).first(),
        "findings_os": exam.eye_findings.filter(eye=EyeFinding.Eye.OS).first(),
        "refraction_objective": exam.refractions.filter(stage=Refraction.Stage.OBJECTIVE).first(),
        "refraction_subjective": exam.refractions.filter(stage=Refraction.Stage.SUBJECTIVE).first(),
        "follow_up": getattr(exam, "follow_up", None),
        "prescription": getattr(exam, "eyeglass_prescription", None),
        "previous_prescription": get_previous_prescription(exam.patient, exam),
        "diagnoses": exam.diagnoses.select_related("diagnosis").all(),
    }
    return ctx


@clinic_permission_required("clinical.add_clinicalexamination")
@require_POST
def consultation_start(request, visit_pk):
    visit = get_object_or_404(
        Visit.objects.select_related("patient", "appointment", "practitioner"),
        pk=visit_pk,
    )
    if not request.user.is_clinician:
        messages.error(request, "Only clinicians can start consultations.")
        return redirect("visits:queue")
    try:
        examination = start_consultation(visit, request.user)
    except ValidationError as exc:
        messages.error(request, exc.messages[0] if hasattr(exc, "messages") else str(exc))
        return redirect("visits:queue")
    messages.success(request, f"Consultation started for {visit.patient.full_name}.")
    return redirect("clinical:consultation", visit_pk=visit.pk)


@clinic_permission_required("clinical.view_clinicalexamination")
def consultation_workspace(request, visit_pk):
    visit = get_object_or_404(
        Visit.objects.select_related("patient", "appointment", "practitioner"),
        pk=visit_pk,
    )
    if not request.user.is_clinician and not request.user.has_perm("clinical.change_clinicalexamination"):
        messages.error(request, "You do not have permission to access the clinical workspace.")
        return redirect("visits:queue")

    examination, _ = get_or_create_examination(visit, request.user)
    related = get_or_create_related(examination)
    is_finalized = examination.status == ClinicalExamination.Status.FINALIZED
    can_edit = _can_edit_examination(examination, request.user)
    can_finalize = request.user.has_perm("clinical.finalize_examination") and not is_finalized
    can_amend = request.user.has_perm("clinical.amend_finalized_examination") and is_finalized
    can_complete = request.user.has_perm("visits.change_visit") and visit.status == visit.Status.IN_CONSULTATION

    if request.method == "POST":
        section = request.POST.get("section")
        if is_finalized and section not in {"amend", "complete_visit"}:
            messages.error(request, "This examination has been finalized and cannot be edited.")
            return redirect("clinical:consultation", visit_pk=visit.pk)

        if section == "history" and can_edit:
            form = HistoryForm(request.POST, instance=examination)
            if form.is_valid():
                form.save()
                messages.success(request, "History saved.")
                return redirect("clinical:consultation", visit_pk=visit.pk)

        elif section == "visual_acuity" and can_edit:
            va = related["visual_acuity"]
            form = VisualAcuityForm(request.POST, instance=va)
            if form.is_valid():
                form.save()
                messages.success(request, "Visual acuity saved.")
                return redirect("clinical:consultation", visit_pk=visit.pk)

        elif section == "refraction_objective" and can_edit:
            refraction = examination.refractions.get(stage=Refraction.Stage.OBJECTIVE)
            form = RefractionForm(request.POST, instance=refraction)
            if form.is_valid():
                form.save()
                messages.success(request, "Objective refraction saved.")
                return redirect("clinical:consultation", visit_pk=visit.pk)

        elif section == "refraction_subjective" and can_edit:
            refraction = examination.refractions.get(stage=Refraction.Stage.SUBJECTIVE)
            form = RefractionForm(request.POST, instance=refraction)
            if form.is_valid():
                form.save()
                messages.success(request, "Subjective refraction saved.")
                return redirect("clinical:consultation", visit_pk=visit.pk)

        elif section == "measurements" and can_edit:
            measurements = related["measurements"]
            form = MeasurementForm(request.POST, instance=measurements)
            if form.is_valid():
                form.save()
                messages.success(request, "Measurements saved.")
                return redirect("clinical:consultation", visit_pk=visit.pk)

        elif section == "findings_od" and can_edit:
            finding = examination.eye_findings.get(eye=EyeFinding.Eye.OD)
            form = EyeFindingForm(request.POST, instance=finding)
            if form.is_valid():
                form.save()
                messages.success(request, "OD findings saved.")
                return redirect("clinical:consultation", visit_pk=visit.pk)

        elif section == "findings_os" and can_edit:
            finding = examination.eye_findings.get(eye=EyeFinding.Eye.OS)
            form = EyeFindingForm(request.POST, instance=finding)
            if form.is_valid():
                form.save()
                messages.success(request, "OS findings saved.")
                return redirect("clinical:consultation", visit_pk=visit.pk)

        elif section == "diagnoses" and can_edit:
            formset = ExaminationDiagnosisFormSet(request.POST, instance=examination)
            if formset.is_valid():
                formset.save()
                messages.success(request, "Diagnoses updated.")
                return redirect("clinical:consultation", visit_pk=visit.pk)

        elif section == "assessment" and can_edit:
            form = AssessmentForm(request.POST, instance=examination)
            if form.is_valid():
                form.save()
                messages.success(request, "Assessment saved.")
                return redirect("clinical:consultation", visit_pk=visit.pk)

        elif section == "prescription" and can_edit:
            prescription = getattr(examination, "eyeglass_prescription", None)
            if not prescription:
                prescription = EyeglassPrescription(
                    examination=examination,
                    patient=examination.patient,
                    visit=examination.visit,
                    prescriber=request.user,
                )
            form = PrescriptionForm(request.POST, instance=prescription)
            if form.is_valid():
                form.save()
                messages.success(request, "Prescription saved.")
                return redirect("clinical:consultation", visit_pk=visit.pk)

        elif section == "follow_up" and can_edit:
            follow_up = getattr(examination, "follow_up", None)
            form = FollowUpForm(request.POST, instance=follow_up)
            if form.is_valid():
                form.save()
                messages.success(request, "Follow-up saved.")
                return redirect("clinical:consultation", visit_pk=visit.pk)

        elif section == "draft" and can_edit:
            try:
                save_draft(examination, request.user)
                messages.success(request, "Draft saved.")
            except ValidationError as exc:
                messages.error(request, str(exc))
            return redirect("clinical:consultation", visit_pk=visit.pk)

        elif section == "finalize" and can_finalize:
            try:
                finalize_examination(examination, request.user)
                messages.success(request, "Examination finalized.")
            except ValidationError as exc:
                messages.error(request, str(exc))
            return redirect("clinical:consultation", visit_pk=visit.pk)

        elif section == "amend" and can_amend:
            reason = request.POST.get("reason", "")
            try:
                amend_finalized_examination(examination, request.user, reason=reason)
                messages.success(request, "Examination reopened for amendment.")
            except ValidationError as exc:
                messages.error(request, str(exc))
            return redirect("clinical:consultation", visit_pk=visit.pk)

        elif section == "complete_visit" and can_complete:
            try:
                complete_visit(visit, request.user)
                messages.success(request, "Visit completed.")
            except ValidationError as exc:
                messages.error(request, str(exc))
            return redirect("visits:queue")

        elif section == "create_follow_up_appointment":
            follow_up = getattr(examination, "follow_up", None)
            if follow_up:
                try:
                    create_follow_up_appointment(follow_up, request.user)
                    messages.success(request, "Follow-up appointment created.")
                except ValidationError as exc:
                    messages.error(request, str(exc))
            return redirect("clinical:consultation", visit_pk=visit.pk)

        messages.error(request, "This action is not permitted.")
        return redirect("clinical:consultation", visit_pk=visit.pk)

    # GET request - build forms
    ctx = _examination_context(examination)
    ctx.update(
        {
            "visit": visit,
            "examination": examination,
            "patient": visit.patient,
            "is_finalized": is_finalized,
            "can_edit": can_edit,
            "can_finalize": can_finalize,
            "can_amend": can_amend,
            "can_complete": can_complete,
            "page_title": "Continue Consultation" if examination.pk else "New Consultation",
            "history_form": HistoryForm(instance=examination),
            "visual_acuity_form": VisualAcuityForm(instance=related["visual_acuity"]),
            "refraction_objective_form": RefractionForm(instance=ctx["refraction_objective"]),
            "refraction_subjective_form": RefractionForm(instance=ctx["refraction_subjective"]),
            "measurements_form": MeasurementForm(instance=related["measurements"]),
            "findings_od_form": EyeFindingForm(instance=ctx["findings_od"]),
            "findings_os_form": EyeFindingForm(instance=ctx["findings_os"]),
            "assessment_form": AssessmentForm(instance=examination),
            "prescription_form": PrescriptionForm(instance=ctx["prescription"]),
            "follow_up_form": FollowUpForm(instance=ctx["follow_up"]),
            "diagnosis_formset": ExaminationDiagnosisFormSet(instance=examination),
            "diagnosis_form": DiagnosisForm(),
            "previous_prescription": ctx["previous_prescription"],
            "patient_context": _patient_context(visit.patient, request.user),
        }
    )
    return render(request, "clinical/consultation_workspace.html", ctx)


@clinic_permission_required("clinical.view_clinicalexamination")
def examination_detail(request, pk):
    examination = get_object_or_404(
        ClinicalExamination.objects.select_related(
            "patient", "visit", "practitioner", "created_by", "updated_by"
        ),
        pk=pk,
    )
    ctx = _examination_context(examination)
    ctx.update(
        {
            "examination": examination,
            "patient": examination.patient,
            "visit": examination.visit,
            "can_amend": request.user.has_perm("clinical.amend_finalized_examination"),
        }
    )
    return render(request, "clinical/examination_detail.html", ctx)


@clinic_permission_required("clinical.amend_finalized_examination")
@require_POST
def examination_amend(request, pk):
    examination = get_object_or_404(ClinicalExamination, pk=pk)
    if examination.status != ClinicalExamination.Status.FINALIZED:
        messages.error(request, "Only finalized examinations can be amended.")
        return redirect("clinical:examination_detail", pk=pk)
    reason = request.POST.get("reason", "")
    try:
        amend_finalized_examination(examination, request.user, reason=reason)
        messages.success(request, "Examination reopened for amendment.")
    except ValidationError as exc:
        messages.error(request, str(exc))
    return redirect("clinical:consultation", visit_pk=examination.visit.pk)


@clinic_permission_required("clinical.view_finalized_prescription")
def prescription_print(request, pk):
    prescription = get_object_or_404(
        EyeglassPrescription.objects.select_related(
            "patient", "visit", "examination", "prescriber", "prescriber__staff_profile"
        ),
        pk=pk,
    )
    clinic = None
    try:
        from clinic.models import ClinicConfiguration
        clinic = ClinicConfiguration.active()
    except Exception:
        pass
    return render(
        request,
        "clinical/prescription_print.html",
        {
            "prescription": prescription,
            "clinic": clinic,
            "patient": prescription.patient,
            "prescriber": prescription.prescriber,
            "examination": prescription.examination,
        },
    )


def ajax_diagnoses(request):
    query = request.GET.get("q", "")
    results = []
    if query:
        results = list(
            Diagnosis.objects.filter(name__icontains=query, is_active=True)
            .values("id", "name")[:20]
        )
    from django.http import JsonResponse
    return JsonResponse({"results": results})
