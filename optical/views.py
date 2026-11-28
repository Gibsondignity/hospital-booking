from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.db.models import Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from accounts.models import StaffRole
from clinic.auth import clinic_permission_required
from dashboard.modal import form_saved_response, render_dashboard_form
from clinical.models import EyeglassPrescription

from .forms import (
    CancellationForm,
    CollectionForm,
    CollectionDateCorrectionForm,
    CollectionLineFormSet,
    FrameForm,
    LensFeatureForm,
    LensProductForm,
    OpticalLabForm,
    OpticalOrderForm,
    OpticalOrderItemForm,
    ProductionForm,
    QualityCheckForm,
    StockAdjustmentForm,
)
from .models import CollectionRecord, CollectionRecordLine, Frame, InventoryMovement, LensFeature, LensProduct, OpticalLab, OpticalOrder, OpticalOrderItem
from .services import (
    ALLOWED_TRANSITIONS,
    add_order_item,
    adjust_frame_stock,
    cancel_order,
    collect_order,
    correct_collection_date,
    confirm_order,
    create_order_from_prescription,
    record_quality_check,
    recalculate_order,
    remove_order_item,
    transition_order,
)


def _message_error(request, exc):
    message = exc.messages[0] if hasattr(exc, "messages") else str(exc)
    messages.error(request, message)


def _order_queryset():
    return OpticalOrder.objects.select_related(
        "patient", "prescription", "prescribing_practitioner", "assigned_optician", "lab"
    ).prefetch_related("items__frame", "items__lens_product", "items__feature_lines__feature")


@clinic_permission_required("optical.view_opticalorder")
def optical_dashboard(request):
    today = timezone.localdate()
    month_start = today.replace(day=1)
    orders = OpticalOrder.objects.all()
    metrics = {
        "new_orders": orders.filter(order_date=today).count(),
        "in_production": orders.filter(status__in=[OpticalOrder.Status.IN_PRODUCTION, OpticalOrder.Status.QUALITY_CHECK]).count(),
        "at_lab": orders.filter(status=OpticalOrder.Status.SENT_TO_LAB).count(),
        "ready": orders.filter(status=OpticalOrder.Status.READY).count(),
        "overdue": orders.overdue().count(),
        "collected_month": orders.filter(status=OpticalOrder.Status.COLLECTED, collection_at__date__gte=month_start).count(),
        "low_stock": Frame.objects.low_stock().count(),
        "out_of_stock": Frame.objects.out_of_stock().count(),
    }
    ready = _order_queryset().filter(status=OpticalOrder.Status.READY).order_by("actual_ready_at")[:8]
    overdue = _order_queryset().overdue().order_by("expected_ready_date")[:8]
    recent = _order_queryset().order_by("-created_at")[:8]
    today = timezone.localdate()
    metrics["renewal_due_soon"] = CollectionRecordLine.objects.due_soon(days=60, on_date=today).count()
    metrics["renewal_overdue"] = CollectionRecordLine.objects.overdue(on_date=today).count()
    metrics["collection_date_review"] = CollectionRecordLine.objects.needs_date_review().count()
    due_work = CollectionRecordLine.objects.active_cycles().select_related(
        "collection_record__patient", "order_item__order",
    ).filter(renewal_due_date__lte=today + timedelta(days=60)).order_by("renewal_due_date")[:8]
    return render(request, "optical/dashboard.html", {
        "metrics": metrics, "ready_orders": ready, "overdue_orders": overdue,
        "recent_orders": recent, "renewal_work": due_work,
    })


@clinic_permission_required("optical.view_collectionrecordline")
def renewal_worklist(request):
    today = timezone.localdate()
    selected_filter = request.GET.get("filter", "due_soon")
    query = request.GET.get("q", "").strip()
    rows = CollectionRecordLine.objects.select_related(
        "collection_record__patient", "collection_record__handed_over_by",
        "order_item__order", "previous_cycle",
    )
    counts = {
        "due_soon": CollectionRecordLine.objects.due_soon(days=60, on_date=today).count(),
        "overdue": CollectionRecordLine.objects.overdue(on_date=today).count(),
        "review": CollectionRecordLine.objects.needs_date_review().count(),
    }
    if selected_filter == "overdue":
        rows = rows.overdue(on_date=today).order_by("renewal_due_date", "pk")
    elif selected_filter == "review":
        rows = rows.needs_date_review().order_by("created_at", "pk")
    else:
        selected_filter = "due_soon"
        rows = rows.due_soon(days=60, on_date=today).order_by("renewal_due_date", "pk")
    if query:
        rows = rows.filter(
            Q(collection_record__patient__first_name__icontains=query)
            | Q(collection_record__patient__last_name__icontains=query)
            | Q(collection_record__patient__patient_number__icontains=query)
            | Q(frame_model__icontains=query)
        )
    page = Paginator(rows, 30).get_page(request.GET.get("page"))
    from clinical.models import ClinicalExamination, EyeglassPrescription
    prescription_cache = {}
    for line in page.object_list:
        patient_id = line.collection_record.patient_id
        if patient_id not in prescription_cache:
            prescription_cache[patient_id] = EyeglassPrescription.objects.filter(
                patient_id=patient_id,
                status=EyeglassPrescription.Status.ACTIVE,
                examination__status=ClinicalExamination.Status.FINALIZED,
                issues__isnull=False,
            ).select_related("patient").order_by("-issue_date", "-pk").first()
        line.renewal_prescription = prescription_cache[patient_id]
    filters = request.GET.copy()
    filters.pop("page", None)
    return render(request, "optical/renewal_worklist.html", {
        "page_obj": page,
        "counts": counts,
        "selected_filter": selected_filter,
        "query": query,
        "pagination_query": filters.urlencode(),
    })


@clinic_permission_required("optical.view_collectionrecord")
def collection_record_print(request, pk):
    record = get_object_or_404(
        CollectionRecord.objects.select_related("patient", "order", "handed_over_by", "prescription_issue")
        .prefetch_related("lines__order_item"), pk=pk,
    )
    from clinic.models import ClinicConfiguration
    return render(request, "optical/collection_print.html", {
        "record": record, "clinic": ClinicConfiguration.active(),
        "lines": record.lines.select_related("order_item"),
    })


@clinic_permission_required("optical.correct_collection_date")
def collection_date_correct(request, pk):
    record = get_object_or_404(CollectionRecord.objects.select_related("order", "patient"), pk=pk)
    form = CollectionDateCorrectionForm(request.POST or None, initial={
        "corrected_collected_at": timezone.localtime(record.effective_collected_at).strftime("%Y-%m-%dT%H:%M"),
    })
    if request.method == "POST" and form.is_valid():
        try:
            correct_collection_date(
                record, request.user,
                corrected_collected_at=form.cleaned_data["corrected_collected_at"],
                reason=form.cleaned_data["reason"],
            )
            messages.success(request, "Collection date corrected and pending renewal reminders recalculated.")
            return form_saved_response(request, reverse("optical:order_detail", kwargs={"pk": record.order_id}))
        except ValidationError as exc:
            _message_error(request, exc)
    return render_dashboard_form(request, "shared/form.html", {
        "form": form, "page_title": f"Correct collection date · {record.order.order_number}",
        "submit_label": "Save audited correction",
    })


@clinic_permission_required("optical.view_opticalorder")
def order_list(request):
    orders = _order_queryset()
    query = request.GET.get("q", "")
    status = request.GET.get("status", "")
    optician = request.GET.get("optician", "")
    date = request.GET.get("date", "")
    ready = request.GET.get("ready", "")
    orders = orders.search(query)
    if status in OpticalOrder.Status.values:
        orders = orders.filter(status=status)
    if optician.isdigit():
        orders = orders.filter(assigned_optician_id=optician)
    if date:
        orders = orders.filter(order_date=date)
    if ready == "1":
        orders = orders.ready_for_collection()
    page = Paginator(orders, 20).get_page(request.GET.get("page"))
    from django.contrib.auth import get_user_model
    opticians = get_user_model().objects.filter(role=StaffRole.OPTICIAN, is_active=True)
    return render(request, "optical/order_list.html", {
        "page_obj": page, "query": query, "selected_status": status, "selected_optician": optician,
        "selected_date": date, "ready_only": ready, "status_choices": OpticalOrder.Status.choices, "opticians": opticians,
    })


@clinic_permission_required("optical.add_opticalorder")
def order_create(request, prescription_pk):
    prescription = get_object_or_404(
        EyeglassPrescription.objects.select_related("patient", "visit", "prescriber", "examination"),
        pk=prescription_pk,
    )
    if prescription.status != EyeglassPrescription.Status.ACTIVE or prescription.examination.status != prescription.examination.Status.FINALIZED:
        messages.error(request, "Only a finalized active prescription can create an optical order.")
        return redirect("patients:detail", pk=prescription.patient_id)
    expired = prescription.lifecycle_status == EyeglassPrescription.Status.EXPIRED
    if expired and not request.user.has_perm("optical.override_expired_prescription"):
        messages.error(request, "This prescription has expired. An administrator must authorize its use.")
        return redirect("patients:detail", pk=prescription.patient_id)
    renewal_of = None
    renewal_id = request.GET.get("renewal_of", "").strip()
    if renewal_id.isdigit():
        renewal_of = get_object_or_404(
            CollectionRecordLine.objects.active_cycles().select_related("collection_record__patient"),
            pk=int(renewal_id), collection_record__patient=prescription.patient,
        )
    order_form = OpticalOrderForm(request.POST or None, prefix="order", initial={"expected_ready_date": timezone.localdate() + timedelta(days=7)})
    item_form = OpticalOrderItemForm(request.POST or None, prefix="item")
    if request.method == "POST" and order_form.is_valid() and item_form.is_valid():
        values = {field: order_form.cleaned_data[field] for field in order_form.Meta.fields}
        order = create_order_from_prescription(prescription, request.user, **values)
        item_values = {field: item_form.cleaned_data[field] for field in item_form.Meta.fields if field != "lens_features"}
        try:
            add_order_item(
                order, request.user, renewal_of=renewal_of,
                feature_ids=item_form.cleaned_data["lens_features"].values_list("pk", flat=True), **item_values,
            )
        except ValidationError as exc:
            order.delete()
            _message_error(request, exc)
        else:
            messages.success(request, f"Draft optical order {order.order_number} created.")
            return form_saved_response(request, reverse("optical:order_detail", kwargs={"pk": order.pk}))
    return render_dashboard_form(request, "optical/order_form.html", {
        "order_form": order_form, "item_form": item_form, "prescription": prescription,
        "frames": Frame.objects.active().select_related("category").order_by("-quantity_in_stock", "brand", "name"),
        "expired": expired, "renewal_of": renewal_of, "page_title": "Create glasses order", "modal_size": "lg",
    })


@clinic_permission_required("optical.view_opticalorder")
def order_detail(request, pk):
    order = get_object_or_404(_order_queryset(), pk=pk)
    next_statuses = ALLOWED_TRANSITIONS.get(order.status, set())
    return render(request, "optical/order_detail.html", {
        "order": order, "next_statuses": next_statuses,
        "can_edit": order.status == OpticalOrder.Status.DRAFT and request.user.has_perm("optical.change_opticalorder"),
        "collection_records": order.collection_records.prefetch_related("lines", "date_corrections__corrected_by").order_by("collected_at", "pk"),
    })


@clinic_permission_required("optical.change_opticalorder")
def order_edit(request, pk):
    order = get_object_or_404(OpticalOrder, pk=pk)
    if order.status != OpticalOrder.Status.DRAFT:
        messages.error(request, "Only draft orders can be edited.")
        return redirect("optical:order_detail", pk=pk)
    form = OpticalOrderForm(request.POST or None, instance=order)
    if request.method == "POST" and form.is_valid():
        order = form.save(commit=False)
        order.updated_by = request.user
        order.save()
        try:
            recalculate_order(order, user=request.user)
        except ValidationError as exc:
            _message_error(request, exc)
        else:
            messages.success(request, "Order details and pricing updated.")
            return form_saved_response(request, reverse("optical:order_detail", kwargs={"pk": pk}))
    return render_dashboard_form(request, "optical/order_edit.html", {"form": form, "order": order, "page_title": f"Edit {order.order_number}", "modal_size": "lg"})


@clinic_permission_required("optical.add_opticalorderitem")
def order_item_add(request, pk):
    order = get_object_or_404(OpticalOrder.objects.select_related("prescription", "patient"), pk=pk)
    if order.status != OpticalOrder.Status.DRAFT:
        messages.error(request, "Pairs can only be added while the order is a draft.")
        return redirect("optical:order_detail", pk=pk)
    form = OpticalOrderItemForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        values = {field: form.cleaned_data[field] for field in form.Meta.fields if field != "lens_features"}
        try:
            add_order_item(order, request.user, feature_ids=form.cleaned_data["lens_features"].values_list("pk", flat=True), **values)
        except ValidationError as exc:
            _message_error(request, exc)
        else:
            messages.success(request, "Additional pair added.")
            return form_saved_response(request, reverse("optical:order_detail", kwargs={"pk": order.pk}))
    return render_dashboard_form(request, "optical/order_item_form.html", {"form": form, "order": order, "prescription": order.prescription, "frames": Frame.objects.active().select_related("category"), "page_title": "Add another pair", "modal_size": "lg"})


@clinic_permission_required("optical.delete_opticalorderitem")
@require_POST
def order_item_remove(request, pk):
    item = get_object_or_404(OpticalOrderItem.objects.select_related("order"), pk=pk)
    order_pk = item.order_id
    try:
        remove_order_item(item, request.user)
        messages.success(request, "Pair removed from draft order.")
    except ValidationError as exc:
        _message_error(request, exc)
    return redirect("optical:order_detail", pk=order_pk)


@clinic_permission_required("optical.confirm_optical_order")
@require_POST
def order_confirm(request, pk):
    order = get_object_or_404(OpticalOrder, pk=pk)
    try:
        confirm_order(order, request.user, expired_override_reason=request.POST.get("expired_override_reason", ""))
        messages.success(request, "Order confirmed and frame stock allocated.")
    except ValidationError as exc:
        _message_error(request, exc)
    return redirect("optical:order_detail", pk=pk)


@clinic_permission_required("optical.manage_optical_production")
@require_POST
def order_transition(request, pk, new_status):
    order = get_object_or_404(OpticalOrder, pk=pk)
    permission_by_status = {
        OpticalOrder.Status.READY: "optical.mark_optical_ready",
        OpticalOrder.Status.COLLECTED: "optical.collect_optical_order",
        OpticalOrder.Status.CANCELLED: "optical.cancel_optical_order",
    }
    required = permission_by_status.get(new_status)
    if required and not request.user.has_perm(required):
        raise PermissionDenied
    try:
        transition_order(order, new_status, request.user, request.POST.get("note", ""))
        messages.success(request, "Order status updated.")
    except ValidationError as exc:
        _message_error(request, exc)
    return redirect("optical:order_detail", pk=pk)


@clinic_permission_required("optical.manage_optical_production")
def order_production(request, pk):
    order = get_object_or_404(OpticalOrder, pk=pk)
    form = ProductionForm(request.POST or None, instance=order)
    if request.method == "POST" and form.is_valid():
        order = form.save(commit=False)
        order.updated_by = request.user
        order.save()
        messages.success(request, "Production details saved.")
        return form_saved_response(request, reverse("optical:order_detail", kwargs={"pk": pk}))
    return render_dashboard_form(request, "optical/production_form.html", {"form": form, "order": order, "page_title": f"Production · {order.order_number}"})


@clinic_permission_required("optical.perform_optical_quality_check")
def order_quality_check(request, pk):
    order = get_object_or_404(OpticalOrder, pk=pk)
    form = QualityCheckForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            record_quality_check(order, request.user, passed=form.cleaned_data["passed"], notes=form.cleaned_data["notes"])
            messages.success(request, "Quality check recorded.")
            return form_saved_response(request, reverse("optical:order_detail", kwargs={"pk": pk}))
        except ValidationError as exc:
            _message_error(request, exc)
    return render_dashboard_form(request, "optical/quality_form.html", {"form": form, "order": order, "page_title": f"Quality check · {order.order_number}"})


@clinic_permission_required("optical.collect_optical_order")
def order_collect(request, pk):
    order = get_object_or_404(_order_queryset(), pk=pk)
    if order.status != OpticalOrder.Status.READY:
        messages.error(request, "This order is not ready for collection.")
        return redirect("optical:order_detail", pk=pk)
    order_items = list(order.items.select_related("frame", "lens_product").prefetch_related("feature_lines__feature").all())
    prior_quantities = {
        row["order_item_id"]: row["quantity__sum"] or 0
        for row in CollectionRecordLine.objects.filter(order_item__order=order)
        .values("order_item_id").annotate(Sum("quantity"))
    }
    initial_lines = []
    item_info = {}
    for item in order_items:
        remaining = max(item.quantity - prior_quantities.get(item.pk, 0), 0)
        if remaining:
            initial_lines.append({"item_id": item.pk, "quantity": remaining})
            item_info[item.pk] = {"item": item, "remaining": remaining}
    form = CollectionForm(request.POST or None)
    line_formset = CollectionLineFormSet(request.POST or None, prefix="lines", initial=initial_lines)
    for line_form in line_formset:
        item_id = line_form.initial.get("item_id")
        line_form.pair_info = item_info.get(item_id)
    line_forms_valid = line_formset.is_valid() if request.method == "POST" else False
    if request.method == "POST" and form.is_valid() and line_forms_valid:
        submitted_ids = [line.cleaned_data["item_id"] for line in line_formset]
        if len(submitted_ids) != len(set(submitted_ids)) or set(submitted_ids) != set(item_info):
            line_formset._non_form_errors = line_formset.error_class(["The pair list changed. Reload this collection form and try again."])
        else:
            values = {field: form.cleaned_data[field] for field in form.Meta.fields}
            values["item_quantities"] = {
                line.cleaned_data["item_id"]: {
                    "quantity": line.cleaned_data["quantity"],
                    "fitting_notes": line.cleaned_data["fitting_notes"],
                }
                for line in line_formset if line.cleaned_data
            }
            try:
                collect_order(order, request.user, **values)
                messages.success(request, "Handover recorded with its clinic-local two-year renewal date.")
                return form_saved_response(request, reverse("optical:order_detail", kwargs={"pk": pk}))
            except ValidationError as exc:
                _message_error(request, exc)
    return render_dashboard_form(request, "optical/collection_confirm.html", {
        "form": form, "line_formset": line_formset, "order": order,
        "item_info": item_info, "page_title": "Confirm collection",
    })


@clinic_permission_required("optical.cancel_optical_order")
def order_cancel(request, pk):
    order = get_object_or_404(OpticalOrder, pk=pk)
    form = CancellationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            cancel_order(order, request.user, form.cleaned_data["reason"])
            messages.success(request, "Order cancelled.")
            return form_saved_response(request, reverse("optical:order_detail", kwargs={"pk": pk}))
        except ValidationError as exc:
            _message_error(request, exc)
    return render_dashboard_form(request, "optical/cancel_form.html", {"form": form, "order": order, "page_title": f"Cancel {order.order_number}"})


@clinic_permission_required("optical.view_frame")
def frame_list(request):
    query = request.GET.get("q", "")
    stock = request.GET.get("stock", "")
    frames = Frame.objects.select_related("category").search(query)
    if stock == "available":
        frames = frames.in_stock()
    elif stock == "low":
        frames = frames.low_stock()
    elif stock == "out":
        frames = frames.out_of_stock()
    return render(request, "optical/frame_list.html", {"frames": frames, "query": query, "stock_filter": stock})


@clinic_permission_required("optical.add_frame")
def frame_create(request):
    form = FrameForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        opening = form.cleaned_data.pop("opening_quantity", 0) or 0
        frame = form.save()
        if opening:
            adjust_frame_stock(frame, opening, InventoryMovement.MovementType.OPENING, request.user, "Opening stock")
        messages.success(request, f"Frame {frame.sku} created.")
        return form_saved_response(request, reverse("optical:frame_list"))
    return render_dashboard_form(request, "shared/form.html", {"form": form, "page_title": "Add frame", "submit_label": "Save frame"})


@clinic_permission_required("optical.view_frame")
@require_GET
def frame_search(request):
    frames = Frame.objects.select_related("category").search(request.GET.get("q", ""))
    if request.GET.get("available") == "1":
        frames = frames.in_stock()
    return JsonResponse({"results": [{"id": frame.pk, "sku": frame.sku, "label": str(frame), "price": str(frame.selling_price), "stock": frame.quantity_in_stock} for frame in frames[:25]]})


@clinic_permission_required("optical.adjust_frame_stock")
def stock_adjust(request):
    form = StockAdjustmentForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            adjust_frame_stock(form.cleaned_data["frame"], form.cleaned_data["quantity"], form.cleaned_data["movement_type"], request.user, form.cleaned_data["notes"])
            messages.success(request, "Stock movement recorded.")
            return form_saved_response(request, reverse("optical:stock_movements"))
        except ValidationError as exc:
            _message_error(request, exc)
    return render_dashboard_form(request, "shared/form.html", {"form": form, "page_title": "Adjust frame stock", "submit_label": "Record movement"})


@clinic_permission_required("optical.view_inventorymovement")
def stock_movements(request):
    movements = InventoryMovement.objects.select_related("frame", "order", "user")
    query = request.GET.get("q", "").strip()
    movement_type = request.GET.get("movement_type", "").strip()
    if query:
        movements = movements.filter(
            Q(frame__sku__icontains=query)
            | Q(frame__brand__icontains=query)
            | Q(frame__name__icontains=query)
            | Q(order__order_number__icontains=query)
            | Q(notes__icontains=query)
        )
    if movement_type in InventoryMovement.MovementType.values:
        movements = movements.filter(movement_type=movement_type)
    movements = movements[:100]
    return render(request, "optical/stock_movements.html", {
        "movements": movements,
        "query": query,
        "selected_type": movement_type,
        "movement_type_choices": InventoryMovement.MovementType.choices,
    })


@clinic_permission_required("optical.view_lensproduct")
def lens_list(request):
    lenses = LensProduct.objects.prefetch_related("available_features")
    query = request.GET.get("q", "").strip()
    lens_type = request.GET.get("lens_type", "").strip()
    status = request.GET.get("status", "").strip()
    if query:
        lenses = lenses.filter(
            Q(code__icontains=query)
            | Q(name__icontains=query)
            | Q(material__icontains=query)
        )
    if lens_type in LensProduct.LensType.values:
        lenses = lenses.filter(lens_type=lens_type)
    if status == "active":
        lenses = lenses.filter(is_active=True)
    elif status == "inactive":
        lenses = lenses.filter(is_active=False)
    features = LensFeature.objects.all()
    return render(request, "optical/lens_list.html", {
        "lenses": lenses,
        "features": features,
        "query": query,
        "selected_type": lens_type,
        "selected_status": status,
        "lens_type_choices": LensProduct.LensType.choices,
    })


@clinic_permission_required("optical.add_lensproduct")
def lens_create(request):
    form = LensProductForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Lens product created.")
        return form_saved_response(request, reverse("optical:lens_list"))
    return render_dashboard_form(request, "shared/form.html", {"form": form, "page_title": "Add lens product", "submit_label": "Save lens"})


@clinic_permission_required("optical.add_lensfeature")
def feature_create(request):
    form = LensFeatureForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Lens feature created.")
        return form_saved_response(request, reverse("optical:lens_list"))
    return render_dashboard_form(request, "shared/form.html", {"form": form, "page_title": "Add lens feature", "submit_label": "Save feature"})


@clinic_permission_required("optical.view_opticallab")
def lab_list(request):
    labs = OpticalLab.objects.all()
    query = request.GET.get("q", "").strip()
    status = request.GET.get("status", "").strip()
    if query:
        labs = labs.filter(
            Q(name__icontains=query)
            | Q(contact_person__icontains=query)
            | Q(phone__icontains=query)
            | Q(email__icontains=query)
        )
    if status == "active":
        labs = labs.filter(is_active=True)
    elif status == "inactive":
        labs = labs.filter(is_active=False)
    return render(request, "optical/lab_list.html", {
        "labs": labs,
        "query": query,
        "selected_status": status,
    })


@clinic_permission_required("optical.add_opticallab")
def lab_create(request):
    form = OpticalLabForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Optical laboratory created.")
        return form_saved_response(request, reverse("optical:lab_list"))
    return render_dashboard_form(request, "shared/form.html", {"form": form, "page_title": "Add optical laboratory", "submit_label": "Save laboratory"})
