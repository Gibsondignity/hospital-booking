"""Optical catalogue, inventory, production, and collection records."""

from datetime import timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.db.models import F, Q
from django.utils import timezone

from clinic.services import next_identifier

MONEY_ZERO = Decimal("0.00")


class FrameCategory(models.Model):
    name = models.CharField(max_length=80, unique=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "Frame categories"

    def __str__(self):
        return self.name


class FrameQuerySet(models.QuerySet):
    def active(self):
        return self.filter(is_active=True)

    def in_stock(self):
        return self.active().filter(quantity_in_stock__gt=0)

    def low_stock(self):
        return self.active().filter(quantity_in_stock__gt=0, quantity_in_stock__lte=F("reorder_level"))

    def out_of_stock(self):
        return self.active().filter(quantity_in_stock__lte=0)

    def search(self, query):
        if not (query or "").strip():
            return self
        return self.filter(
            Q(sku__icontains=query) | Q(brand__icontains=query) |
            Q(model_name__icontains=query) | Q(name__icontains=query)
        )


class Frame(models.Model):
    class FrameType(models.TextChoices):
        OPTICAL = "optical", "Optical"
        SUNGLASSES = "sunglasses", "Sunglasses"
        SAFETY = "safety", "Safety"
        CHILDREN = "children", "Children"

    class Audience(models.TextChoices):
        UNISEX = "unisex", "Unisex"
        WOMEN = "women", "Women"
        MEN = "men", "Men"
        CHILDREN = "children", "Children"

    sku = models.CharField(max_length=40, unique=True)
    brand = models.CharField(max_length=100, blank=True)
    model_name = models.CharField(max_length=100, blank=True)
    name = models.CharField(max_length=140)
    category = models.ForeignKey(FrameCategory, on_delete=models.PROTECT, related_name="frames")
    audience = models.CharField(max_length=16, choices=Audience.choices, default=Audience.UNISEX)
    frame_type = models.CharField(max_length=16, choices=FrameType.choices, default=FrameType.OPTICAL)
    material = models.CharField(max_length=80, blank=True)
    colour = models.CharField(max_length=80, blank=True)
    size = models.CharField(max_length=50, blank=True, help_text="For example 52-18-140")
    cost_price = models.DecimalField(max_digits=12, decimal_places=2, default=MONEY_ZERO, validators=[MinValueValidator(MONEY_ZERO)])
    selling_price = models.DecimalField(max_digits=12, decimal_places=2, default=MONEY_ZERO, validators=[MinValueValidator(MONEY_ZERO)])
    quantity_in_stock = models.PositiveIntegerField(default=0)
    reorder_level = models.PositiveIntegerField(default=1)
    supplier_reference = models.CharField(max_length=100, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = FrameQuerySet.as_manager()

    class Meta:
        ordering = ["brand", "name", "sku"]
        indexes = [models.Index(fields=["is_active", "quantity_in_stock"])]
        permissions = [
            ("adjust_frame_stock", "Can adjust frame stock"),
            ("view_frame_cost", "Can view frame cost prices"),
        ]

    def __str__(self):
        label = " ".join(value for value in (self.brand, self.model_name or self.name) if value)
        return f"{self.sku} · {label or self.name}"


class LensFeature(models.Model):
    code = models.CharField(max_length=40, unique=True)
    name = models.CharField(max_length=100, unique=True)
    description = models.TextField(blank=True)
    additional_price = models.DecimalField(max_digits=12, decimal_places=2, default=MONEY_ZERO, validators=[MinValueValidator(MONEY_ZERO)])
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class LensProduct(models.Model):
    class LensType(models.TextChoices):
        SINGLE_VISION = "single_vision", "Single vision"
        READING = "reading", "Reading"
        BIFOCAL = "bifocal", "Bifocal"
        PROGRESSIVE = "progressive", "Progressive"
        OCCUPATIONAL = "occupational", "Occupational"
        PLANO = "plano", "Plano"

    code = models.CharField(max_length=40, unique=True)
    name = models.CharField(max_length=140)
    lens_type = models.CharField(max_length=24, choices=LensType.choices)
    material = models.CharField(max_length=80)
    refractive_index = models.CharField(max_length=20, blank=True)
    coating = models.CharField(max_length=100, blank=True)
    cost_price = models.DecimalField(max_digits=12, decimal_places=2, default=MONEY_ZERO, validators=[MinValueValidator(MONEY_ZERO)])
    selling_price = models.DecimalField(max_digits=12, decimal_places=2, default=MONEY_ZERO, validators=[MinValueValidator(MONEY_ZERO)])
    available_features = models.ManyToManyField(LensFeature, blank=True, related_name="lens_products")
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["lens_type", "name"]

    def __str__(self):
        index = f" · {self.refractive_index}" if self.refractive_index else ""
        return f"{self.code} · {self.name}{index}"


class OpticalLab(models.Model):
    name = models.CharField(max_length=140, unique=True)
    contact_person = models.CharField(max_length=120, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    address = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class OpticalOrderQuerySet(models.QuerySet):
    def overdue(self, on_date=None):
        day = on_date or timezone.localdate()
        return self.exclude(status__in=[OpticalOrder.Status.READY, OpticalOrder.Status.COLLECTED, OpticalOrder.Status.CANCELLED]).filter(expected_ready_date__lt=day)

    def ready_for_collection(self):
        return self.filter(status=OpticalOrder.Status.READY)

    def ready_unnotified(self):
        return self.ready_for_collection().filter(collection_notification_sent_at__isnull=True)

    def search(self, query):
        if not (query or "").strip():
            return self
        return self.filter(
            Q(order_number__icontains=query) | Q(patient__first_name__icontains=query) |
            Q(patient__last_name__icontains=query) | Q(patient__patient_number__icontains=query) |
            Q(patient__phone__icontains=query)
        )


class OpticalOrder(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        CONFIRMED = "confirmed", "Confirmed"
        AWAITING_MATERIALS = "awaiting_materials", "Awaiting materials"
        IN_PRODUCTION = "in_production", "In production"
        SENT_TO_LAB = "sent_to_lab", "Sent to lab"
        RETURNED_FROM_LAB = "returned_from_lab", "Returned from lab"
        QUALITY_CHECK = "quality_check", "Quality check"
        READY = "ready", "Ready for collection"
        COLLECTED = "collected", "Collected"
        CANCELLED = "cancelled", "Cancelled"

    class Priority(models.TextChoices):
        ROUTINE = "routine", "Routine"
        URGENT = "urgent", "Urgent"

    class DiscountType(models.TextChoices):
        NONE = "none", "No discount"
        FIXED = "fixed", "Fixed amount"
        PERCENTAGE = "percentage", "Percentage"

    order_number = models.CharField(max_length=24, unique=True, editable=False)
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="optical_orders")
    prescription = models.ForeignKey("clinical.EyeglassPrescription", on_delete=models.PROTECT, related_name="optical_orders")
    prescription_issue = models.ForeignKey(
        "clinical.EyeglassPrescriptionIssue", on_delete=models.PROTECT, null=True, blank=True,
        related_name="optical_orders",
    )
    visit = models.ForeignKey("visits.Visit", on_delete=models.PROTECT, related_name="optical_orders", null=True, blank=True)
    prescribing_practitioner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="prescribed_optical_orders")
    assigned_optician = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, related_name="assigned_optical_orders", null=True, blank=True)
    order_date = models.DateField(default=timezone.localdate, db_index=True)
    priority = models.CharField(max_length=12, choices=Priority.choices, default=Priority.ROUTINE)
    expected_ready_date = models.DateField(null=True, blank=True, db_index=True)
    actual_ready_at = models.DateTimeField(null=True, blank=True)
    collection_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.DRAFT, db_index=True)
    internal_notes = models.TextField(blank=True)
    patient_notes = models.TextField(blank=True)
    discount_type = models.CharField(max_length=12, choices=DiscountType.choices, default=DiscountType.NONE)
    discount_value = models.DecimalField(max_digits=12, decimal_places=2, default=MONEY_ZERO, validators=[MinValueValidator(MONEY_ZERO)])
    discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=MONEY_ZERO, editable=False)
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=MONEY_ZERO, editable=False)
    total = models.DecimalField(max_digits=12, decimal_places=2, default=MONEY_ZERO, editable=False)
    discount_applied_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="optical_discounts")
    production_started_at = models.DateTimeField(null=True, blank=True)
    production_mode = models.CharField(max_length=16, choices=[("in_house", "In-house"), ("external_lab", "External lab")], default="in_house")
    lab = models.ForeignKey(OpticalLab, on_delete=models.PROTECT, null=True, blank=True, related_name="orders")
    lab_job_reference = models.CharField(max_length=80, blank=True)
    sent_to_lab_at = models.DateTimeField(null=True, blank=True)
    expected_lab_return_date = models.DateField(null=True, blank=True)
    returned_from_lab_at = models.DateTimeField(null=True, blank=True)
    production_notes = models.TextField(blank=True)
    collection_notification_sent_at = models.DateTimeField(null=True, blank=True)
    ready_marked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="ready_optical_orders")
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="cancelled_optical_orders")
    cancellation_reason = models.TextField(blank=True)
    expired_prescription_override_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="optical_expiry_overrides")
    expired_prescription_override_reason = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_optical_orders")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="updated_optical_orders")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = OpticalOrderQuerySet.as_manager()

    class Meta:
        ordering = ["-order_date", "-created_at"]
        indexes = [models.Index(fields=["status", "expected_ready_date"]), models.Index(fields=["assigned_optician", "status"])]
        permissions = [
            ("confirm_optical_order", "Can confirm optical orders"),
            ("manage_optical_production", "Can manage optical production"),
            ("perform_optical_quality_check", "Can perform optical quality checks"),
            ("mark_optical_ready", "Can mark optical orders ready"),
            ("collect_optical_order", "Can record optical order collection"),
            ("cancel_optical_order", "Can cancel optical orders"),
            ("override_expired_prescription", "Can override expired prescriptions for optical orders"),
            ("correct_collection_date", "Can correct collection dates with an audit reason"),
        ]

    def __str__(self):
        return f"{self.order_number} · {self.patient.full_name}"

    @property
    def collection_record(self):
        """Compatibility accessor for the first handover on older order screens."""
        return self.collection_records.order_by("collected_at", "pk").first()

    def clean(self):
        errors = {}
        if self.pk and self.status != self.Status.DRAFT:
            previous = type(self).objects.filter(pk=self.pk).values("prescription_id", "prescription_issue_id").first()
            if previous and (
                previous["prescription_id"] != self.prescription_id
                or previous["prescription_issue_id"] != self.prescription_issue_id
            ):
                errors["prescription_issue"] = "A confirmed order keeps its original issued prescription version."
        if not self.pk and not self.prescription_issue_id:
            errors["prescription_issue"] = "New optical orders must use an issued prescription version."
        if self.prescription_id and self.patient_id != self.prescription.patient_id:
            errors["patient"] = "The order patient must match the prescription patient."
        if self.prescription_id and self.visit_id and self.visit_id != self.prescription.visit_id:
            errors["visit"] = "The order visit must match the prescription visit."
        if self.prescription_id and self.prescribing_practitioner_id != self.prescription.prescriber_id:
            errors["prescribing_practitioner"] = "The prescribing practitioner must match the clinical prescription."
        if self.prescription_issue_id and self.prescription_issue.prescription_id != self.prescription_id:
            errors["prescription_issue"] = "The issued prescription version must match the prescription record."
        if self.assigned_optician_id and self.assigned_optician.role != "optician":
            errors["assigned_optician"] = "Assign an optician to this order."
        if self.discount_type == self.DiscountType.PERCENTAGE and self.discount_value > Decimal("100.00"):
            errors["discount_value"] = "Percentage discount cannot exceed 100%."
        if self.discount_type == self.DiscountType.NONE and self.discount_value:
            errors["discount_value"] = "Choose a discount type before entering a discount."
        if self.production_mode == "external_lab" and self.status in {self.Status.SENT_TO_LAB, self.Status.RETURNED_FROM_LAB} and not self.lab_id:
            errors["lab"] = "Select the external laboratory."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        if not self.order_number:
            with transaction.atomic():
                self.order_number = next_identifier(key="optical_order", prefix="OPT")
                return super().save(*args, **kwargs)
        return super().save(*args, **kwargs)

    @property
    def is_overdue(self):
        return bool(self.expected_ready_date and self.expected_ready_date < timezone.localdate() and self.status not in {self.Status.READY, self.Status.COLLECTED, self.Status.CANCELLED})

    @property
    def prescription_validity_label(self):
        if self.prescription.valid_until and self.prescription.valid_until < timezone.localdate():
            return "Expired"
        if self.prescription.valid_until and self.prescription.valid_until <= timezone.localdate() + timedelta(days=30):
            return "Expiring soon"
        return "Active"


class OpticalOrderItem(models.Model):
    order = models.ForeignKey(OpticalOrder, on_delete=models.CASCADE, related_name="items")
    renewal_of = models.ForeignKey(
        "optical.CollectionRecordLine", on_delete=models.PROTECT, null=True, blank=True,
        related_name="renewal_order_items",
    )
    pair_label = models.CharField(max_length=80, default="Primary pair")
    frame = models.ForeignKey(Frame, on_delete=models.PROTECT, related_name="order_items", null=True, blank=True)
    patient_supplied_frame = models.BooleanField(default=False)
    patient_frame_description = models.CharField(max_length=180, blank=True)
    lens_product = models.ForeignKey(LensProduct, on_delete=models.PROTECT, related_name="order_items")
    lens_features = models.ManyToManyField(LensFeature, through="OpticalOrderItemFeature", blank=True)
    quantity = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1)])
    prescription_type = models.CharField(max_length=20)
    od_sphere = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    od_cylinder = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    od_axis = models.PositiveSmallIntegerField(null=True, blank=True, validators=[MaxValueValidator(180)])
    od_add = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    od_prism = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    od_base = models.CharField(max_length=20, blank=True)
    os_sphere = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    os_cylinder = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    os_axis = models.PositiveSmallIntegerField(null=True, blank=True, validators=[MaxValueValidator(180)])
    os_add = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    os_prism = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    os_base = models.CharField(max_length=20, blank=True)
    binocular_pd = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    od_monocular_pd = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    os_monocular_pd = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    frame_price = models.DecimalField(max_digits=12, decimal_places=2, default=MONEY_ZERO)
    lens_price = models.DecimalField(max_digits=12, decimal_places=2, default=MONEY_ZERO)
    extras_price = models.DecimalField(max_digits=12, decimal_places=2, default=MONEY_ZERO)
    other_service_price = models.DecimalField(max_digits=12, decimal_places=2, default=MONEY_ZERO, validators=[MinValueValidator(MONEY_ZERO)])
    line_total = models.DecimalField(max_digits=12, decimal_places=2, default=MONEY_ZERO)
    frame_allocated = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["pk"]

    def __str__(self):
        return f"{self.order.order_number} · {self.pair_label}"

    def clean(self):
        errors = {}
        if self.renewal_of_id and self.order_id and self.renewal_of.collection_record.patient_id != self.order.patient_id:
            errors["renewal_of"] = "A renewal must continue a glasses cycle for this same patient."
        if self.renewal_of_id and (
            not self.renewal_of.is_active_cycle
            or self.renewal_of.remaining_quantity < self.quantity
        ):
            errors["renewal_of"] = "The selected glasses cycle no longer has enough unrenewed pairs."
        if self.patient_supplied_frame and self.frame_id:
            errors["frame"] = "Do not select inventory for a patient-supplied frame."
        if not self.patient_supplied_frame and not self.frame_id:
            errors["frame"] = "Select a frame or mark it as patient supplied."
        if self.patient_supplied_frame and not self.patient_frame_description:
            errors["patient_frame_description"] = "Describe the patient-supplied frame."
        if self.order_id and self.order.status != OpticalOrder.Status.DRAFT and self.pk:
            existing = type(self).objects.filter(pk=self.pk).first()
            if existing and any(getattr(existing, field) != getattr(self, field) for field in self.snapshot_fields()):
                errors["order"] = "Confirmed prescription snapshots cannot be changed."
        if errors:
            raise ValidationError(errors)

    @classmethod
    def snapshot_fields(cls):
        return (
            "prescription_type", "od_sphere", "od_cylinder", "od_axis", "od_add", "od_prism", "od_base",
            "os_sphere", "os_cylinder", "os_axis", "os_add", "os_prism", "os_base",
            "binocular_pd", "od_monocular_pd", "os_monocular_pd",
        )

    def copy_prescription(self):
        prescription = self.order.prescription
        for field in self.snapshot_fields():
            setattr(self, field, getattr(prescription, field))

    def save(self, *args, **kwargs):
        if not self.pk and self.order_id:
            self.copy_prescription()
        self.full_clean()
        return super().save(*args, **kwargs)


class OpticalOrderItemFeature(models.Model):
    item = models.ForeignKey(OpticalOrderItem, on_delete=models.CASCADE, related_name="feature_lines")
    feature = models.ForeignKey(LensFeature, on_delete=models.PROTECT, related_name="order_feature_lines")
    price_at_order = models.DecimalField(max_digits=12, decimal_places=2, default=MONEY_ZERO)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["item", "feature"], name="optical_unique_feature_per_item")]


class InventoryMovement(models.Model):
    class MovementType(models.TextChoices):
        OPENING = "opening", "Opening stock"
        STOCK_IN = "stock_in", "Purchase / stock-in"
        ALLOCATION = "allocation", "Order allocation"
        ADJUSTMENT = "adjustment", "Adjustment"
        RETURN = "return", "Return"
        DAMAGED = "damaged", "Damaged"
        CANCELLATION = "cancellation", "Cancellation reversal"

    frame = models.ForeignKey(Frame, on_delete=models.PROTECT, related_name="inventory_movements")
    quantity = models.IntegerField(help_text="Positive adds stock; negative removes stock")
    movement_type = models.CharField(max_length=16, choices=MovementType.choices)
    order = models.ForeignKey(OpticalOrder, on_delete=models.PROTECT, related_name="inventory_movements", null=True, blank=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="optical_inventory_movements")
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["-timestamp"]
        indexes = [models.Index(fields=["frame", "timestamp"])]

    def clean(self):
        if not self.quantity:
            raise ValidationError({"quantity": "Movement quantity cannot be zero."})

    def __str__(self):
        return f"{self.frame.sku} · {self.quantity:+d}"


class OpticalOrderStatusHistory(models.Model):
    order = models.ForeignKey(OpticalOrder, on_delete=models.CASCADE, related_name="status_history")
    previous_status = models.CharField(max_length=24, blank=True)
    new_status = models.CharField(max_length=24, choices=OpticalOrder.Status.choices)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="optical_status_changes")
    changed_at = models.DateTimeField(auto_now_add=True, db_index=True)
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["changed_at", "pk"]


class QualityCheck(models.Model):
    order = models.ForeignKey(OpticalOrder, on_delete=models.CASCADE, related_name="quality_checks")
    checked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="optical_quality_checks")
    checked_at = models.DateTimeField(default=timezone.now)
    passed = models.BooleanField()
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["-checked_at"]


class CollectionRecordQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("Collection events are immutable; correct a date through the audited workflow.")

    def delete(self):
        raise ValidationError("Collection events cannot be deleted.")

    def bulk_update(self, objs, fields, **kwargs):
        raise ValidationError("Collection events are immutable.")

    def bulk_create(self, objs, **kwargs):
        raise ValidationError("Use the audited optical collection workflow.")


class CollectionRecord(models.Model):
    class CollectorType(models.TextChoices):
        PATIENT = "patient", "Patient"
        REPRESENTATIVE = "representative", "Representative"

    order = models.ForeignKey(OpticalOrder, on_delete=models.PROTECT, related_name="collection_records")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="glasses_collections", null=True, blank=True)
    prescription_issue = models.ForeignKey(
        "clinical.EyeglassPrescriptionIssue", on_delete=models.PROTECT, related_name="collection_records",
        null=True, blank=True,
    )
    collected_at = models.DateTimeField(default=timezone.now)
    collector_type = models.CharField(max_length=16, choices=CollectorType.choices, default=CollectorType.PATIENT)
    collector_name = models.CharField(max_length=140, blank=True)
    collector_phone = models.CharField(max_length=30, blank=True)
    handed_over_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="optical_handovers")
    notes = models.TextField(blank=True)

    objects = CollectionRecordQuerySet.as_manager()

    @property
    def effective_collected_at(self):
        correction = self.date_corrections.order_by("-corrected_at", "-pk").first()
        return correction.new_collected_at if correction else self.collected_at

    def clean(self):
        if self.collector_type == self.CollectorType.REPRESENTATIVE and not self.collector_name:
            raise ValidationError({"collector_name": "Record the representative's name."})
        if not self.pk and not self.patient_id:
            raise ValidationError({"patient": "A collection must identify its patient."})
        if not self.pk and not self.prescription_issue_id:
            raise ValidationError({"prescription_issue": "A collection must retain the issued prescription version."})
        if self.order_id and self.patient_id and self.patient_id != self.order.patient_id:
            raise ValidationError({"patient": "The collection patient must match the optical order."})
        if self.order_id and self.prescription_issue_id and self.prescription_issue_id != self.order.prescription_issue_id:
            raise ValidationError({"prescription_issue": "Use the prescription version linked to the optical order."})

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("Collection events are immutable; correct dates with the audited workflow.")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Collection events cannot be deleted.")


def glasses_renewal_due_date(collected_at, clinic=None):
    """Return the clinic-local collection date plus two calendar years."""
    clinic = clinic or None
    timezone_name = clinic.timezone if clinic else settings.TIME_ZONE
    try:
        local_timezone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, TypeError):
        local_timezone = ZoneInfo(settings.TIME_ZONE)
    collected_date = timezone.localtime(collected_at, local_timezone).date() if timezone.is_aware(collected_at) else collected_at.date()
    target_year = collected_date.year + 2
    try:
        return collected_date.replace(year=target_year)
    except ValueError:
        return collected_date.replace(year=target_year, day=28)


class CollectionRecordLineQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("Collected pair history can only change through collection workflows.")

    def delete(self):
        raise ValidationError("Collected pair history cannot be deleted.")

    def bulk_update(self, objs, fields, **kwargs):
        raise ValidationError("Collected pair history can only change through collection workflows.")

    def bulk_create(self, objs, **kwargs):
        raise ValidationError("Use the audited optical collection workflow.")

    def active_cycles(self):
        return self.filter(is_active_cycle=True, remaining_quantity__gt=0, historical_date_needs_review=False)

    def overdue(self, on_date=None):
        return self.active_cycles().filter(renewal_due_date__lt=on_date or timezone.localdate())

    def due_soon(self, days=60, on_date=None):
        day = on_date or timezone.localdate()
        return self.active_cycles().filter(renewal_due_date__range=(day, day + timedelta(days=days)))

    def needs_date_review(self):
        return self.filter(historical_date_needs_review=True)


class CollectionRecordLine(models.Model):
    """One or more identical pairs handed over in a specific collection event."""

    class Status(models.TextChoices):
        COLLECTED = "collected", "Collected"

    collection_record = models.ForeignKey(CollectionRecord, on_delete=models.PROTECT, related_name="lines")
    order_item = models.ForeignKey(OpticalOrderItem, on_delete=models.PROTECT, related_name="collection_lines")
    quantity = models.PositiveSmallIntegerField()
    remaining_quantity = models.PositiveSmallIntegerField(default=0)
    pair_label = models.CharField(max_length=80)
    frame_model = models.CharField(max_length=220, blank=True)
    lens_type = models.CharField(max_length=80, blank=True)
    lens_material = models.CharField(max_length=100, blank=True)
    coating_or_tint = models.CharField(max_length=220, blank=True)
    fitting_notes = models.TextField(blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.COLLECTED)
    renewal_due_date = models.DateField(null=True, blank=True, db_index=True)
    previous_cycle = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="renewal_cycles")
    is_active_cycle = models.BooleanField(default=True, db_index=True)
    historical_date_needs_review = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]
        indexes = [models.Index(fields=["is_active_cycle", "renewal_due_date"])]

    objects = CollectionRecordLineQuerySet.as_manager()

    def clean(self):
        if self.quantity < 1:
            raise ValidationError({"quantity": "Record at least one pair in a collection event."})
        if self.collection_record_id and self.order_item_id and self.collection_record.order_id != self.order_item.order_id:
            raise ValidationError({"order_item": "Collected pairs must belong to this optical order."})
        if self.previous_cycle_id and self.previous_cycle.collection_record.patient_id != self.collection_record.patient_id:
            raise ValidationError({"previous_cycle": "A renewal must belong to the same patient."})
        if not self.historical_date_needs_review and self.renewal_due_date is None:
            raise ValidationError({"renewal_due_date": "A verified collection needs a renewal due date."})
        if self.remaining_quantity > self.quantity:
            raise ValidationError({"remaining_quantity": "Remaining renewal quantity cannot exceed the collected quantity."})

    def save(self, *args, **kwargs):
        if self.pk and not (
            getattr(self, "_allow_cycle_balance_update", False)
            or getattr(self, "_allow_date_correction", False)
        ):
            raise ValidationError("Collected pair history cannot be edited outside collection workflows.")
        if not self.pk and not self.remaining_quantity:
            self.remaining_quantity = self.quantity
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Collected pair history cannot be deleted.")


class CollectionDateCorrectionQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("Collection date corrections are append-only.")

    def delete(self):
        raise ValidationError("Collection date corrections are append-only.")

    def bulk_update(self, objs, fields, **kwargs):
        raise ValidationError("Collection date corrections are append-only.")

    def bulk_create(self, objs, **kwargs):
        raise ValidationError("Use the audited collection date correction workflow.")


class CollectionDateCorrection(models.Model):
    collection_record = models.ForeignKey(CollectionRecord, on_delete=models.PROTECT, related_name="date_corrections")
    old_collected_at = models.DateTimeField()
    new_collected_at = models.DateTimeField()
    corrected_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="optical_collection_corrections")
    reason = models.TextField()
    corrected_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-corrected_at", "-pk"]

    objects = CollectionDateCorrectionQuerySet.as_manager()

    def clean(self):
        if not self.reason.strip():
            raise ValidationError({"reason": "A correction reason is required."})

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("Collection date corrections are append-only audit records.")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Collection date corrections cannot be deleted.")
