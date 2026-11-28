from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from clinic.auth import clinic_permission_required
from clinic.services import log_event
from dashboard.modal import form_saved_response, render_dashboard_form

from .forms import WalkInVisitForm
from .models import Visit


@clinic_permission_required("visits.view_visit")
def visit_list(request):
    from django.utils.dateparse import parse_date
    visits = Visit.objects.select_related("patient", "practitioner", "appointment")
    query = request.GET.get("q", "").strip()
    status = request.GET.get("status", "").strip()
    date_from = parse_date(request.GET.get("date_from", ""))
    date_to = parse_date(request.GET.get("date_to", ""))
    sort = request.GET.get("sort", "newest").strip()
    if query:
        visits = visits.filter(
            Q(visit_number__icontains=query)
            | Q(patient__first_name__icontains=query)
            | Q(patient__last_name__icontains=query)
            | Q(patient__patient_number__icontains=query)
            | Q(patient__phone__icontains=query)
        )
    if status in Visit.Status.values:
        visits = visits.filter(status=status)
    if date_from:
        visits = visits.filter(checked_in_at__date__gte=date_from)
    if date_to:
        visits = visits.filter(checked_in_at__date__lte=date_to)
    if sort == "oldest":
        visits = visits.order_by("checked_in_at", "pk")
    else:
        sort = "newest"
        visits = visits.order_by("-checked_in_at", "-pk")
    page = Paginator(visits, 20).get_page(request.GET.get("page"))
    filters = request.GET.copy()
    filters.pop("page", None)
    return render(request, "visits/list.html", {
        "page_obj": page,
        "query": query,
        "selected_status": status,
        "date_from": date_from.isoformat() if date_from else "",
        "date_to": date_to.isoformat() if date_to else "",
        "selected_sort": sort,
        "status_choices": Visit.Status.choices,
        "pagination_query": filters.urlencode(),
    })


@clinic_permission_required("visits.view_visit")
def waiting_queue(request):
    visits = Visit.objects.select_related("patient", "practitioner", "appointment", "clinical_examination").filter(
        status__in=[Visit.Status.WAITING, Visit.Status.IN_CONSULTATION],
        checked_in_at__date=timezone.localdate(),
    )
    query = request.GET.get("q", "").strip()
    status = request.GET.get("status", "").strip()
    visit_type = request.GET.get("visit_type", "").strip()
    if query:
        visits = visits.filter(
            Q(visit_number__icontains=query)
            | Q(patient__first_name__icontains=query)
            | Q(patient__last_name__icontains=query)
            | Q(patient__patient_number__icontains=query)
            | Q(patient__phone__icontains=query)
        )
    if status in [Visit.Status.WAITING, Visit.Status.IN_CONSULTATION]:
        visits = visits.filter(status=status)
    if visit_type in Visit.VisitType.values:
        visits = visits.filter(visit_type=visit_type)
    return render(request, "visits/queue.html", {
        "visits": visits,
        "query": query,
        "selected_status": status,
        "selected_type": visit_type,
        "visit_type_choices": Visit.VisitType.choices,
    })


@clinic_permission_required("visits.add_visit")
def walk_in(request):
    form = WalkInVisitForm(request.POST or None, initial={"patient": request.GET.get("patient")})
    if request.method == "POST" and form.is_valid():
        visit = form.save(commit=False)
        visit.visit_type = Visit.VisitType.WALK_IN
        visit.created_by = request.user
        visit.save()
        log_event(actor=request.user, action="visit.walk_in_created", resource=visit)
        messages.success(request, f"Walk-in visit {visit.visit_number} created.")
        return form_saved_response(request, "visits:queue")
    return render_dashboard_form(request, "visits/walk_in_form.html", {"form": form, "page_title": "Register walk-in visit", "submit_label": "Check patient in"})


@clinic_permission_required("visits.change_visit")
@require_POST
def visit_status(request, pk):
    from clinical.services import complete_visit, start_consultation

    visit = get_object_or_404(Visit.objects.select_related("appointment", "patient", "practitioner"), pk=pk)
    new_status = request.POST.get("status")
    try:
        if new_status == Visit.Status.IN_CONSULTATION:
            start_consultation(visit, request.user)
            return redirect("clinical:consultation", visit_pk=visit.pk)
        if new_status == Visit.Status.COMPLETED:
            complete_visit(visit, request.user)
            messages.success(request, "Visit completed.")
            return redirect("visits:queue")
    except ValidationError as exc:
        messages.error(request, exc.messages[0] if hasattr(exc, "messages") else str(exc))
        return redirect("visits:queue")
    else:
        messages.error(request, "This visit status transition is not permitted.")
        return redirect("visits:queue")
