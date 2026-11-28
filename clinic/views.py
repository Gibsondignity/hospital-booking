from django.contrib import messages
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from .auth import clinic_permission_required
from .models import SMSOutboxMessage
from .sms import record_arkesel_delivery_report, retry_after_reconciliation


@clinic_permission_required("clinic.view_clinic_sms_history")
def sms_history(request):
    from django.db.models import Q
    query = request.GET.get("q", "").strip()
    status = request.GET.get("status", "").strip()
    rows = SMSOutboxMessage.objects.select_related("patient").order_by("-created_at")
    if query:
        rows = rows.filter(
            Q(recipient_phone__icontains=query)
            | Q(provider_reference__icontains=query)
            | Q(patient__first_name__icontains=query)
            | Q(patient__last_name__icontains=query)
        )
    if status in SMSOutboxMessage.Status.values:
        rows = rows.filter(status=status)
    page = Paginator(rows, 30).get_page(request.GET.get("page"))
    filters = request.GET.copy()
    filters.pop("page", None)
    return render(request, "clinic/sms_history.html", {
        "page_obj": page,
        "query": query,
        "selected_status": status,
        "status_choices": SMSOutboxMessage.Status.choices,
        "pagination_query": filters.urlencode(),
        "can_reconcile": request.user.has_perm("clinic.reconcile_clinic_sms"),
    })


@clinic_permission_required("clinic.reconcile_clinic_sms")
@require_POST
def sms_reconcile(request, pk):
    row = get_object_or_404(SMSOutboxMessage, pk=pk)
    if row.status != SMSOutboxMessage.Status.UNCERTAIN:
        messages.info(request, "This message no longer needs reconciliation.")
    elif retry_after_reconciliation(pk, actor=request.user):
        messages.success(request, "The checked message has been returned to the queue.")
    else:
        messages.info(request, "Another staff member already reconciled this message.")
    return redirect("clinic:sms_history")


@csrf_exempt
@require_http_methods(["GET", "POST"])
def arkesel_delivery_report(request):
    """Public provider callback; authenticity comes from Arkesel's signed headers."""
    result = record_arkesel_delivery_report(
        query_params=request.GET.dict(),
        timestamp=request.headers.get("X-Arkesel-Webhook-Timestamp", ""),
        signature_header=request.headers.get("X-Arkesel-Webhook-Signature", ""),
        event_id=request.headers.get("X-Arkesel-Webhook-Id", ""),
    )
    if result is None:
        return JsonResponse({"error": "Invalid provider report."}, status=401)
    return JsonResponse({"received": True})
