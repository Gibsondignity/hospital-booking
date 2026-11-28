from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.dateparse import parse_date
from django.utils import timezone
from django.views.decorators.http import require_POST

from clinic.auth import clinic_permission_required
from clinic.models import SMSOutboxMessage
from clinic.services import log_event
from clinic.services import normalise_ghana_phone
from clinic.sms import enqueue_appointment_status_message
from dashboard.modal import form_saved_response, render_dashboard_form
from patients.forms import PatientForm
from patients.models import Patient
from patients.registration import register_patient
from visits.models import Visit

from .forms import AppointmentForm, RequestAppointmentForm
from .models import Appointment, AppointmentRequest


@clinic_permission_required("appointment.view_appointment")
def appointment_list(request):
    query = request.GET.get("q", "").strip()
    status = request.GET.get("status", "").strip()
    date = request.GET.get("date", "").strip()
    sort = request.GET.get("sort", "soonest").strip()
    appointments = Appointment.objects.select_related("patient", "practitioner")
    if query:
        appointments = appointments.filter(
            Q(reference__icontains=query)
            | Q(patient__first_name__icontains=query)
            | Q(patient__last_name__icontains=query)
            | Q(patient__patient_number__icontains=query)
            | Q(patient__phone__icontains=query)
        )
    if status in Appointment.Status.values:
        appointments = appointments.filter(status=status)
    selected_date = parse_date(date) if date else None
    if selected_date:
        appointments = appointments.filter(appointment_date=selected_date)
    if sort == "newest":
        appointments = appointments.order_by("-appointment_date", "-appointment_time", "-pk")
    elif sort == "oldest":
        appointments = appointments.order_by("appointment_date", "appointment_time", "pk")
    else:
        sort = "soonest"
        appointments = appointments.order_by("-appointment_date", "appointment_time", "pk")
    page = Paginator(appointments, 20).get_page(request.GET.get("page"))
    filters = request.GET.copy()
    filters.pop("page", None)
    return render(request, "appointment/list.html", {
        "page_obj": page,
        "query": query,
        "status_choices": Appointment.Status.choices,
        "selected_status": status if status in Appointment.Status.values else "",
        "selected_date": selected_date.isoformat() if selected_date else "",
        "selected_sort": sort,
        "pagination_query": filters.urlencode(),
        "today": timezone.localdate(),
    })


@clinic_permission_required("appointment.add_appointment")
def appointment_create(request):
    initial = {"patient": request.GET.get("patient")}
    form = AppointmentForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        appointment = form.save(commit=False)
        appointment.created_by = request.user
        appointment.save()
        log_event(actor=request.user, action="appointment.created", resource=appointment)
        messages.success(request, f"Appointment {appointment.reference} scheduled.")
        return form_saved_response(request, "appointment:list")
    return render_dashboard_form(request, "appointment/form.html", {"form": form, "page_title": "Schedule appointment", "submit_label": "Save appointment"})


@clinic_permission_required("appointment.change_appointment")
@require_POST
@transaction.atomic
def appointment_status(request, pk):
    appointment = get_object_or_404(Appointment.objects.select_for_update(), pk=pk)
    new_status = request.POST.get("status")
    allowed_by_current = {
        Appointment.Status.SCHEDULED: {Appointment.Status.CONFIRMED, Appointment.Status.CANCELLED, Appointment.Status.NO_SHOW},
        Appointment.Status.CONFIRMED: {Appointment.Status.CANCELLED, Appointment.Status.NO_SHOW},
    }
    allowed = allowed_by_current.get(appointment.status, set())
    if new_status not in allowed:
        messages.error(request, "This appointment status transition is not permitted.")
        return redirect("appointment:list")
    appointment.status = new_status
    appointment.save(update_fields=["status", "updated_at"])
    if new_status == Appointment.Status.CONFIRMED:
        enqueue_appointment_status_message(appointment, SMSOutboxMessage.Event.APPOINTMENT_CONFIRMED)
    elif new_status == Appointment.Status.CANCELLED:
        enqueue_appointment_status_message(appointment, SMSOutboxMessage.Event.APPOINTMENT_CANCELLED)
    log_event(actor=request.user, action="appointment.status_changed", resource=appointment, metadata={"status": new_status})
    messages.success(request, "Appointment status updated.")
    return redirect("appointment:list")


@clinic_permission_required(("appointment.change_appointment", "visits.add_visit"))
@require_POST
def appointment_check_in(request, pk):
    with transaction.atomic():
        appointment = get_object_or_404(Appointment.objects.select_for_update().select_related("patient"), pk=pk)
        existing_visit = Visit.objects.filter(appointment=appointment).first()
        if existing_visit:
            messages.info(request, f"{appointment.patient.full_name} is already checked in.")
            return redirect("visits:queue")
        if appointment.status not in {Appointment.Status.SCHEDULED, Appointment.Status.CONFIRMED}:
            messages.error(request, "Only scheduled or confirmed appointments can be checked in.")
            return redirect("appointment:list")
        visit = Visit.objects.create(patient=appointment.patient, appointment=appointment, practitioner=appointment.practitioner, chief_complaint=appointment.reason, visit_type=Visit.VisitType.APPOINTMENT, created_by=request.user)
        appointment.status = Appointment.Status.CHECKED_IN
        appointment.save(update_fields=["status", "updated_at"])
        log_event(actor=request.user, action="appointment.checked_in", resource=appointment, metadata={"visit_number": visit.visit_number})
    messages.success(request, f"{appointment.patient.full_name} checked in.")
    return redirect("visits:queue")


def _request_patient_matches(appointment_request):
    normalized = normalise_ghana_phone(appointment_request.phone)
    phone_options = {appointment_request.phone, normalized}
    if normalized.startswith("+233"):
        phone_options.update({normalized[1:], "0" + normalized[4:]})
    name_parts = appointment_request.contact_name.strip().split()
    name_filter = Q()
    if len(name_parts) > 1:
        name_filter = Q(first_name__iexact=name_parts[0], last_name__iexact=name_parts[-1])
    candidates = Patient.objects.filter(is_active=True).filter(Q(phone__in=phone_options) | name_filter).distinct().order_by("last_name", "first_name", "patient_number")[:12]
    shared_phone_matches = Patient.objects.filter(is_active=True, phone__in=phone_options).order_by("last_name", "first_name", "patient_number")[:12]
    return candidates, shared_phone_matches


def _render_request_detail(request, appointment_request, scheduling_form=None):
    candidates, shared_phone_matches = _request_patient_matches(appointment_request)
    return render(request, "appointment/request_detail.html", {
        "appointment_request": appointment_request,
        "patient_candidates": candidates,
        "shared_phone_matches": shared_phone_matches,
        "scheduling_form": scheduling_form,
    })


@clinic_permission_required("appointment.manage_appointment_requests")
def appointment_request_list(request):
    status = request.GET.get("status", "")
    requests = AppointmentRequest.objects.select_related("matched_patient", "handled_by", "appointment")
    if status in AppointmentRequest.Status.values:
        requests = requests.filter(status=status)
    page = Paginator(requests, 25).get_page(request.GET.get("page"))
    counts = {value: AppointmentRequest.objects.filter(status=value).count() for value, _label in AppointmentRequest.Status.choices}
    filters = [(value, label, counts[value]) for value, label in AppointmentRequest.Status.choices]
    return render(request, "appointment/request_list.html", {"page_obj": page, "status": status, "status_choices": filters, "counts": counts})


@clinic_permission_required("appointment.manage_appointment_requests")
def appointment_request_detail(request, pk):
    appointment_request = get_object_or_404(AppointmentRequest.objects.select_related("matched_patient", "handled_by", "appointment", "appointment__practitioner"), pk=pk)
    scheduling_form = None
    if appointment_request.matched_patient and appointment_request.status == AppointmentRequest.Status.MATCHED:
        scheduling_form = RequestAppointmentForm(initial={
            "appointment_date": appointment_request.preferred_date,
            "appointment_time": appointment_request.preferred_time or "09:00",
            "appointment_type": Appointment.AppointmentType.OTHER,
        })
    return _render_request_detail(request, appointment_request, scheduling_form)


@clinic_permission_required(("appointment.manage_appointment_requests", "patients.view_patient"))
@require_POST
def appointment_request_match(request, pk):
    patient = get_object_or_404(Patient, pk=request.POST.get("patient"), is_active=True)
    with transaction.atomic():
        appointment_request = get_object_or_404(AppointmentRequest.objects.select_for_update(), pk=pk)
        if appointment_request.status in {AppointmentRequest.Status.CONVERTED, AppointmentRequest.Status.CLOSED}:
            messages.error(request, "This request can no longer be matched.")
        elif appointment_request.matched_patient_id:
            messages.error(request, "A patient is already linked to this request.")
        else:
            appointment_request.matched_patient = patient
            appointment_request.patient_match = AppointmentRequest.PatientMatch.EXISTING
            appointment_request.status = AppointmentRequest.Status.MATCHED
            appointment_request.handled_by = request.user
            appointment_request.save(update_fields=["matched_patient", "patient_match", "status", "handled_by", "updated_at"])
            log_event(actor=request.user, action="appointment_request.patient_matched", resource=appointment_request, metadata={"match_type": "existing"})
            messages.success(request, f"{patient.patient_number} linked to this request.")
    return redirect("appointment:request_detail", pk=pk)


@clinic_permission_required(("appointment.manage_appointment_requests", "patients.add_patient"))
def appointment_request_register_patient(request, pk):
    appointment_request = get_object_or_404(AppointmentRequest, pk=pk)
    if appointment_request.matched_patient_id or appointment_request.status in {AppointmentRequest.Status.CONVERTED, AppointmentRequest.Status.CLOSED}:
        messages.error(request, "This request already has a linked patient or is closed.")
        return redirect("appointment:request_detail", pk=pk)
    name_parts = appointment_request.contact_name.strip().split()
    initial = {
        "first_name": name_parts[0] if name_parts else "",
        "last_name": " ".join(name_parts[1:]),
        "phone": appointment_request.phone,
        "email": appointment_request.email,
    }
    form = PatientForm(request.POST or None, request.FILES or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            locked_request = get_object_or_404(AppointmentRequest.objects.select_for_update(), pk=pk)
            if locked_request.matched_patient_id or locked_request.status in {AppointmentRequest.Status.CONVERTED, AppointmentRequest.Status.CLOSED}:
                messages.error(request, "A patient has already been linked to this request.")
                return redirect("appointment:request_detail", pk=pk)
            patient, created = register_patient(form=form, actor=request.user)
            locked_request.matched_patient = patient
            locked_request.patient_match = AppointmentRequest.PatientMatch.REGISTERED
            locked_request.status = AppointmentRequest.Status.MATCHED
            locked_request.handled_by = request.user
            locked_request.save(update_fields=["matched_patient", "patient_match", "status", "handled_by", "updated_at"])
            log_event(actor=request.user, action="appointment_request.patient_registered", resource=locked_request, metadata={"patient_number": patient.patient_number})
        messages.success(request, f"Patient {patient.patient_number} registered and linked. Review availability to confirm the appointment.")
        return form_saved_response(request, reverse("appointment:request_detail", kwargs={"pk": pk}))
    return render_dashboard_form(request, "appointment/request_register_patient.html", {
        "appointment_request": appointment_request,
        "form": form,
        "page_title": "Register patient from request",
        "modal_size": "lg",
        "duplicate_candidates": getattr(form, "duplicate_candidates", []),
        "shared_phone_matches": _request_patient_matches(appointment_request)[1],
    })


@clinic_permission_required(("appointment.manage_appointment_requests", "appointment.add_appointment"))
@require_POST
def appointment_request_convert(request, pk):
    appointment_request = get_object_or_404(AppointmentRequest.objects.select_related("matched_patient"), pk=pk)
    if appointment_request.status == AppointmentRequest.Status.CONVERTED:
        messages.info(request, "This request has already been converted to an appointment.")
        return redirect("appointment:request_detail", pk=pk)
    if appointment_request.status != AppointmentRequest.Status.MATCHED or not appointment_request.matched_patient_id:
        messages.error(request, "Match or register a patient before confirming an appointment, or reopen the request if it has been closed.")
        return redirect("appointment:request_detail", pk=pk)
    form = RequestAppointmentForm(request.POST)
    already_converted = False
    request_unavailable = False
    if form.is_valid():
        try:
            with transaction.atomic():
                locked_request = get_object_or_404(AppointmentRequest.objects.select_for_update().select_related("matched_patient"), pk=pk)
                if locked_request.status == AppointmentRequest.Status.CONVERTED or hasattr(locked_request, "appointment"):
                    already_converted = True
                elif locked_request.status != AppointmentRequest.Status.MATCHED or not locked_request.matched_patient_id:
                    request_unavailable = True
                else:
                    appointment = Appointment(
                        patient=locked_request.matched_patient,
                        appointment_date=form.cleaned_data["appointment_date"],
                        appointment_time=form.cleaned_data["appointment_time"],
                        practitioner=form.cleaned_data["practitioner"],
                        appointment_type=form.cleaned_data["appointment_type"],
                        status=Appointment.Status.CONFIRMED,
                        created_by=request.user,
                        public_request=locked_request,
                    )
                    appointment.full_clean()
                    appointment.save()
                    enqueue_appointment_status_message(appointment, SMSOutboxMessage.Event.APPOINTMENT_CONFIRMED)
                    locked_request.status = AppointmentRequest.Status.CONVERTED
                    locked_request.handled_by = request.user
                    locked_request.save(update_fields=["status", "handled_by", "updated_at"])
                    log_event(actor=request.user, action="appointment.created", resource=appointment, metadata={"source": "public_request"})
                    log_event(actor=request.user, action="appointment_request.converted", resource=locked_request, metadata={"appointment_reference": appointment.reference})
                    messages.success(request, f"Appointment {appointment.reference} confirmed on the clinic schedule.")
                    return redirect("appointment:list")
        except (IntegrityError, ValidationError):
            form.add_error(None, "That request or appointment slot was just confirmed. Review the request and choose another available slot if needed.")
    if already_converted:
        messages.info(request, "This request has already been converted to an appointment.")
        return redirect("appointment:request_detail", pk=pk)
    if request_unavailable:
        messages.error(request, "Match or register a patient before confirming an appointment, or reopen the request if it has been closed.")
        return redirect("appointment:request_detail", pk=pk)
    appointment_request.refresh_from_db()
    if appointment_request.status == AppointmentRequest.Status.CONVERTED:
        messages.info(request, "This request has already been converted to an appointment.")
        return redirect("appointment:request_detail", pk=pk)
    return _render_request_detail(request, appointment_request, form)


@clinic_permission_required(("appointment.manage_appointment_requests", "appointment.change_appointment"))
@require_POST
def appointment_request_close(request, pk):
    with transaction.atomic():
        appointment_request = get_object_or_404(AppointmentRequest.objects.select_for_update(), pk=pk)
        if appointment_request.status == AppointmentRequest.Status.CONVERTED:
            messages.error(request, "A confirmed appointment request cannot be closed here.")
        else:
            appointment_request.status = AppointmentRequest.Status.CLOSED
            appointment_request.handled_by = request.user
            appointment_request.save(update_fields=["status", "handled_by", "updated_at"])
            log_event(actor=request.user, action="appointment_request.closed", resource=appointment_request)
            messages.success(request, "Request closed.")
    return redirect("appointment:request_list")
