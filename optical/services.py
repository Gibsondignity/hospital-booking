"""Transactional business workflows for optical orders and inventory."""

from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from clinic.services import log_event
from clinical.models import ClinicalExamination, EyeglassPrescription

from .models import (
    CollectionRecord,
    Frame,
    InventoryMovement,
    OpticalOrder,
    OpticalOrderItem,
    OpticalOrderItemFeature,
    OpticalOrderStatusHistory,
    QualityCheck,
)

TWOPLACES = Decimal("0.01")

ALLOWED_TRANSITIONS = {
    OpticalOrder.Status.DRAFT: {OpticalOrder.Status.CONFIRMED, OpticalOrder.Status.CANCELLED},
    OpticalOrder.Status.CONFIRMED: {OpticalOrder.Status.AWAITING_MATERIALS, OpticalOrder.Status.IN_PRODUCTION, OpticalOrder.Status.SENT_TO_LAB, OpticalOrder.Status.CANCELLED},
    OpticalOrder.Status.AWAITING_MATERIALS: {OpticalOrder.Status.IN_PRODUCTION, OpticalOrder.Status.SENT_TO_LAB, OpticalOrder.Status.CANCELLED},
    OpticalOrder.Status.IN_PRODUCTION: {OpticalOrder.Status.SENT_TO_LAB, OpticalOrder.Status.QUALITY_CHECK, OpticalOrder.Status.CANCELLED},
    OpticalOrder.Status.SENT_TO_LAB: {OpticalOrder.Status.RETURNED_FROM_LAB, OpticalOrder.Status.CANCELLED},
    OpticalOrder.Status.RETURNED_FROM_LAB: {OpticalOrder.Status.IN_PRODUCTION, OpticalOrder.Status.QUALITY_CHECK, OpticalOrder.Status.CANCELLED},
    OpticalOrder.Status.QUALITY_CHECK: {OpticalOrder.Status.IN_PRODUCTION, OpticalOrder.Status.READY, OpticalOrder.Status.CANCELLED},
    OpticalOrder.Status.READY: {OpticalOrder.Status.COLLECTED, OpticalOrder.Status.CANCELLED},
    OpticalOrder.Status.COLLECTED: set(),
    OpticalOrder.Status.CANCELLED: set(),
}


def _record_status(order, previous, user, note=""):
    OpticalOrderStatusHistory.objects.create(
        order=order,
        previous_status=previous,
        new_status=order.status,
        changed_by=user,
        note=(note or "")[:255],
    )


def create_order_from_prescription(prescription, user, **values):
    if prescription.status != EyeglassPrescription.Status.ACTIVE or prescription.examination.status != ClinicalExamination.Status.FINALIZED:
        raise ValidationError("Only a finalized eyeglass prescription can create an optical order.")
    order = OpticalOrder(
        patient=prescription.patient,
        prescription=prescription,
        visit=prescription.visit,
        prescribing_practitioner=prescription.prescriber,
        created_by=user,
        updated_by=user,
        **values,
    )
    order.save()
    _record_status(order, "", user, "Order created")
    log_event(actor=user, action="optical.order_created", resource=order, metadata={"order_number": order.order_number, "patient_number": order.patient.patient_number})
    return order


@transaction.atomic
def add_order_item(order, user, *, feature_ids=None, **values):
    order = OpticalOrder.objects.select_for_update().select_related("prescription").get(pk=order.pk)
    if order.status != OpticalOrder.Status.DRAFT:
        raise ValidationError("Pairs can only be changed while an order is a draft.")
    item = OpticalOrderItem(order=order, **values)
    item.save()
    feature_ids = list(feature_ids or [])
    features = item.lens_product.available_features.filter(pk__in=feature_ids, is_active=True)
    OpticalOrderItemFeature.objects.bulk_create([
        OpticalOrderItemFeature(item=item, feature=feature, price_at_order=feature.additional_price)
        for feature in features
    ])
    recalculate_order(order, user=user)
    return item


@transaction.atomic
def remove_order_item(item, user):
    item = OpticalOrderItem.objects.select_for_update().select_related("order").get(pk=item.pk)
    if item.order.status != OpticalOrder.Status.DRAFT:
        raise ValidationError("Pairs can only be removed from draft orders.")
    order = item.order
    item.delete()
    recalculate_order(order, user=user)


def _discount_amount(order, subtotal):
    if order.discount_type == OpticalOrder.DiscountType.NONE:
        return Decimal("0.00")
    if order.discount_type == OpticalOrder.DiscountType.FIXED:
        discount = order.discount_value
    else:
        if order.discount_value > Decimal("100.00"):
            raise ValidationError("Percentage discount cannot exceed 100%.")
        discount = subtotal * order.discount_value / Decimal("100.00")
    discount = discount.quantize(TWOPLACES, rounding=ROUND_HALF_UP)
    if discount > subtotal:
        raise ValidationError("Discount cannot exceed the order subtotal.")
    return discount


@transaction.atomic
def recalculate_order(order, user=None):
    order = OpticalOrder.objects.select_for_update().get(pk=order.pk)
    subtotal = Decimal("0.00")
    for item in order.items.select_related("frame", "lens_product").prefetch_related("feature_lines"):
        if order.status == OpticalOrder.Status.DRAFT:
            item.frame_price = Decimal("0.00") if item.patient_supplied_frame else item.frame.selling_price
            item.lens_price = item.lens_product.selling_price
            item.extras_price = sum((line.price_at_order for line in item.feature_lines.all()), Decimal("0.00"))
        item.line_total = ((item.frame_price + item.lens_price + item.extras_price + item.other_service_price) * item.quantity).quantize(TWOPLACES)
        item.save(update_fields=["frame_price", "lens_price", "extras_price", "line_total", "updated_at"])
        subtotal += item.line_total
    discount = _discount_amount(order, subtotal)
    order.subtotal = subtotal.quantize(TWOPLACES)
    order.discount_amount = discount
    order.total = (order.subtotal - discount).quantize(TWOPLACES)
    if order.discount_value and user:
        order.discount_applied_by = user
    order.updated_by = user or order.updated_by
    order.save(update_fields=["subtotal", "discount_amount", "total", "discount_applied_by", "updated_by", "updated_at"])
    if discount and user:
        log_event(actor=user, action="optical.discount_applied", resource=order, metadata={"order_number": order.order_number, "discount_amount": str(discount)})
    return order


@transaction.atomic
def adjust_frame_stock(frame, quantity, movement_type, user, notes=""):
    if not user.has_perm("optical.adjust_frame_stock"):
        raise PermissionDenied("You do not have permission to adjust frame stock.")
    frame = Frame.objects.select_for_update().get(pk=frame.pk)
    new_quantity = frame.quantity_in_stock + quantity
    if new_quantity < 0:
        raise ValidationError("This movement would make frame stock negative.")
    frame.quantity_in_stock = new_quantity
    frame.save(update_fields=["quantity_in_stock", "updated_at"])
    movement = InventoryMovement.objects.create(frame=frame, quantity=quantity, movement_type=movement_type, user=user, notes=notes)
    log_event(actor=user, action="optical.stock_adjusted", resource=frame, metadata={"sku": frame.sku, "quantity": quantity, "movement_type": movement_type})
    return movement


def _allocate_frame(item, order, user):
    if item.patient_supplied_frame or item.frame_allocated:
        return
    frame = Frame.objects.select_for_update().get(pk=item.frame_id)
    if not frame.is_active or frame.quantity_in_stock < item.quantity:
        raise ValidationError(f"Frame {frame.sku} does not have enough available stock.")
    frame.quantity_in_stock -= item.quantity
    frame.save(update_fields=["quantity_in_stock", "updated_at"])
    InventoryMovement.objects.create(
        frame=frame,
        quantity=-item.quantity,
        movement_type=InventoryMovement.MovementType.ALLOCATION,
        order=order,
        user=user,
        notes=f"Allocated to {order.order_number}",
    )
    item.frame_allocated = True
    item.save(update_fields=["frame_allocated", "updated_at"])
    log_event(actor=user, action="optical.frame_allocated", resource=order, metadata={"order_number": order.order_number, "frame_sku": frame.sku, "quantity": item.quantity})


@transaction.atomic
def confirm_order(order, user, *, expired_override_reason=""):
    order = OpticalOrder.objects.select_for_update().select_related("prescription__examination", "patient").get(pk=order.pk)
    if order.status != OpticalOrder.Status.DRAFT:
        raise ValidationError("Only a draft order can be confirmed.")
    items = list(order.items.select_related("frame", "lens_product"))
    if not items:
        raise ValidationError("Add at least one pair before confirming the order.")
    override_by = None
    override_reason = ""
    if order.prescription.lifecycle_status == EyeglassPrescription.Status.EXPIRED:
        if not user.has_perm("optical.override_expired_prescription"):
            raise ValidationError("This prescription has expired and cannot be used without an authorized override.")
        if not (expired_override_reason or "").strip():
            raise ValidationError("Record a reason for the expired-prescription override.")
        override_by = user
        override_reason = expired_override_reason.strip()
    recalculate_order(order, user=user)
    order.refresh_from_db()
    order.expired_prescription_override_by = override_by
    order.expired_prescription_override_reason = override_reason
    for item in items:
        _allocate_frame(item, order, user)
    previous = order.status
    order.status = OpticalOrder.Status.CONFIRMED
    order.updated_by = user
    order.save(update_fields=["status", "expired_prescription_override_by", "expired_prescription_override_reason", "updated_by", "updated_at"])
    _record_status(order, previous, user, "Order confirmed and stock allocated")
    if override_by:
        log_event(actor=user, action="optical.expired_prescription_override", resource=order, metadata={"order_number": order.order_number, "prescription_number": order.prescription.prescription_number})
    log_event(actor=user, action="optical.order_confirmed", resource=order, metadata={"order_number": order.order_number, "total": str(order.total)})
    return order


@transaction.atomic
def transition_order(order, new_status, user, note=""):
    order = OpticalOrder.objects.select_for_update().get(pk=order.pk)
    if new_status not in ALLOWED_TRANSITIONS.get(order.status, set()):
        raise ValidationError(f"Cannot move an order from {order.get_status_display()} to {dict(OpticalOrder.Status.choices).get(new_status, new_status)}.")
    if new_status == OpticalOrder.Status.READY:
        latest_qc = order.quality_checks.first()
        if not latest_qc or not latest_qc.passed:
            raise ValidationError("A passed quality check is required before marking the order ready.")
        order.actual_ready_at = timezone.now()
        order.ready_marked_by = user
    if new_status == OpticalOrder.Status.IN_PRODUCTION and not order.production_started_at:
        order.production_started_at = timezone.now()
    if new_status == OpticalOrder.Status.SENT_TO_LAB:
        if order.production_mode != "external_lab" or not order.lab_id:
            raise ValidationError("Select external production and a lab before sending this order.")
        order.sent_to_lab_at = timezone.now()
    if new_status == OpticalOrder.Status.RETURNED_FROM_LAB:
        order.returned_from_lab_at = timezone.now()
    previous = order.status
    order.status = new_status
    order.updated_by = user
    order.save()
    _record_status(order, previous, user, note)
    actions = {
        OpticalOrder.Status.IN_PRODUCTION: "optical.production_started",
        OpticalOrder.Status.SENT_TO_LAB: "optical.sent_to_lab",
        OpticalOrder.Status.RETURNED_FROM_LAB: "optical.returned_from_lab",
        OpticalOrder.Status.READY: "optical.ready_for_collection",
    }
    log_event(actor=user, action=actions.get(new_status, "optical.status_changed"), resource=order, metadata={"order_number": order.order_number, "previous_status": previous, "new_status": new_status})
    return order


@transaction.atomic
def record_quality_check(order, user, *, passed, notes=""):
    order = OpticalOrder.objects.select_for_update().get(pk=order.pk)
    if order.status not in {OpticalOrder.Status.IN_PRODUCTION, OpticalOrder.Status.RETURNED_FROM_LAB, OpticalOrder.Status.QUALITY_CHECK}:
        raise ValidationError("This order is not ready for quality checking.")
    previous = order.status
    order.status = OpticalOrder.Status.QUALITY_CHECK if passed else OpticalOrder.Status.IN_PRODUCTION
    order.updated_by = user
    order.save(update_fields=["status", "updated_by", "updated_at"])
    check = QualityCheck.objects.create(order=order, checked_by=user, passed=passed, notes=notes)
    _record_status(order, previous, user, "Quality check passed" if passed else "Quality check failed; returned to production")
    log_event(actor=user, action="optical.quality_check_completed", resource=order, metadata={"order_number": order.order_number, "passed": passed})
    return check


@transaction.atomic
def collect_order(order, user, **collection_values):
    order = OpticalOrder.objects.select_for_update().get(pk=order.pk)
    if order.status != OpticalOrder.Status.READY:
        raise ValidationError("Only an order ready for collection can be handed over.")
    if hasattr(order, "collection_record"):
        raise ValidationError("This order has already been collected.")
    record = CollectionRecord(order=order, handed_over_by=user, **collection_values)
    record.full_clean()
    record.save()
    previous = order.status
    order.status = OpticalOrder.Status.COLLECTED
    order.collection_at = record.collected_at
    order.updated_by = user
    order.save(update_fields=["status", "collection_at", "updated_by", "updated_at"])
    _record_status(order, previous, user, "Order collected")
    log_event(actor=user, action="optical.order_collected", resource=order, metadata={"order_number": order.order_number, "collector_type": record.collector_type})
    return record


@transaction.atomic
def cancel_order(order, user, reason):
    order = OpticalOrder.objects.select_for_update().get(pk=order.pk)
    if order.status in {OpticalOrder.Status.COLLECTED, OpticalOrder.Status.CANCELLED}:
        raise ValidationError("Collected or already-cancelled orders cannot be cancelled.")
    if not (reason or "").strip():
        raise ValidationError("A cancellation reason is required.")
    restore_stock = order.status in {OpticalOrder.Status.CONFIRMED, OpticalOrder.Status.AWAITING_MATERIALS}
    for item in order.items.select_related("frame").filter(frame_allocated=True):
        if restore_stock:
            frame = Frame.objects.select_for_update().get(pk=item.frame_id)
            frame.quantity_in_stock += item.quantity
            frame.save(update_fields=["quantity_in_stock", "updated_at"])
            InventoryMovement.objects.create(
                frame=frame, quantity=item.quantity, movement_type=InventoryMovement.MovementType.CANCELLATION,
                order=order, user=user, notes=f"Cancellation reversal for {order.order_number}",
            )
        item.frame_allocated = False
        item.save(update_fields=["frame_allocated", "updated_at"])
    previous = order.status
    order.status = OpticalOrder.Status.CANCELLED
    order.cancelled_at = timezone.now()
    order.cancelled_by = user
    order.cancellation_reason = reason.strip()
    order.updated_by = user
    order.save()
    _record_status(order, previous, user, "Order cancelled")
    log_event(actor=user, action="optical.order_cancelled", resource=order, metadata={"order_number": order.order_number, "stock_restored": restore_stock})
    return order
