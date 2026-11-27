from django import forms
from django.forms import formset_factory
from django.contrib.auth import get_user_model

from accounts.forms import StyledFormMixin
from accounts.models import StaffRole

from .models import (
    CollectionRecord,
    Frame,
    FrameCategory,
    InventoryMovement,
    LensFeature,
    LensProduct,
    OpticalLab,
    OpticalOrder,
    OpticalOrderItem,
)


class OpticalOrderForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = OpticalOrder
        fields = (
            "assigned_optician", "priority", "expected_ready_date", "production_mode", "lab",
            "lab_job_reference", "expected_lab_return_date", "discount_type", "discount_value",
            "internal_notes", "patient_notes",
        )
        widgets = {
            "expected_ready_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "expected_lab_return_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "internal_notes": forms.Textarea(attrs={"rows": 3}),
            "patient_notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["assigned_optician"].queryset = get_user_model().objects.filter(role=StaffRole.OPTICIAN, is_active=True)
        self.fields["lab"].queryset = OpticalLab.objects.filter(is_active=True)


class OpticalOrderItemForm(StyledFormMixin, forms.ModelForm):
    frame = forms.ModelChoiceField(queryset=Frame.objects.none(), required=False, widget=forms.HiddenInput())
    lens_features = forms.ModelMultipleChoiceField(queryset=LensFeature.objects.none(), required=False, widget=forms.CheckboxSelectMultiple)

    class Meta:
        model = OpticalOrderItem
        fields = (
            "pair_label", "frame", "patient_supplied_frame", "patient_frame_description", "lens_product",
            "lens_features", "quantity", "other_service_price",
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["frame"].queryset = Frame.objects.active()
        self.fields["lens_product"].queryset = LensProduct.objects.filter(is_active=True)
        self.fields["lens_features"].queryset = LensFeature.objects.filter(is_active=True)


class FrameForm(StyledFormMixin, forms.ModelForm):
    opening_quantity = forms.IntegerField(min_value=0, initial=0, required=False, help_text="An opening movement will be recorded.")

    class Meta:
        model = Frame
        exclude = ("quantity_in_stock", "created_at", "updated_at")


class FrameCategoryForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = FrameCategory
        fields = ("name", "description", "is_active")


class LensProductForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = LensProduct
        exclude = ("created_at", "updated_at")
        widgets = {"available_features": forms.CheckboxSelectMultiple}


class LensFeatureForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = LensFeature
        fields = ("code", "name", "description", "additional_price", "is_active")


class OpticalLabForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = OpticalLab
        fields = "__all__"


class StockAdjustmentForm(StyledFormMixin, forms.Form):
    frame = forms.ModelChoiceField(queryset=Frame.objects.none())
    movement_type = forms.ChoiceField(choices=[
        (InventoryMovement.MovementType.STOCK_IN, "Purchase / stock-in"),
        (InventoryMovement.MovementType.ADJUSTMENT, "Adjustment"),
        (InventoryMovement.MovementType.RETURN, "Return"),
        (InventoryMovement.MovementType.DAMAGED, "Damaged"),
    ])
    quantity = forms.IntegerField(help_text="Use a positive number to add stock and a negative number to remove it.")
    notes = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["frame"].queryset = Frame.objects.all()

    def clean(self):
        data = super().clean()
        movement_type = data.get("movement_type")
        quantity = data.get("quantity")
        if quantity == 0:
            self.add_error("quantity", "Quantity cannot be zero.")
        if movement_type == InventoryMovement.MovementType.DAMAGED and quantity and quantity > 0:
            self.add_error("quantity", "Damaged movements must remove stock with a negative quantity.")
        return data


class ProductionForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = OpticalOrder
        fields = ("production_mode", "lab", "lab_job_reference", "expected_lab_return_date", "production_notes", "expected_ready_date")
        widgets = {
            "expected_lab_return_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "expected_ready_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "production_notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["lab"].queryset = OpticalLab.objects.filter(is_active=True)


class QualityCheckForm(StyledFormMixin, forms.Form):
    passed = forms.TypedChoiceField(choices=((True, "Passed"), (False, "Failed")), coerce=lambda value: value == "True", widget=forms.RadioSelect)
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 3}))


class CollectionForm(StyledFormMixin, forms.ModelForm):
    confirm_collection = forms.BooleanField(label="I confirm these glasses have been handed over")

    class Meta:
        model = CollectionRecord
        fields = ("collected_at", "collector_type", "collector_name", "collector_phone", "notes")
        widgets = {
            "collected_at": forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"}),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from django.utils import timezone
        self.fields["collected_at"].input_formats = ["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S%z"]
        if not self.is_bound and not self.initial.get("collected_at"):
            self.initial["collected_at"] = timezone.localtime().strftime("%Y-%m-%dT%H:%M")

    def clean_collected_at(self):
        from django.utils import timezone
        value = self.cleaned_data["collected_at"]
        if value > timezone.now():
            raise forms.ValidationError("The handover time cannot be in the future.")
        return value


class CollectionLineForm(StyledFormMixin, forms.Form):
    item_id = forms.IntegerField(widget=forms.HiddenInput)
    quantity = forms.IntegerField(min_value=0, initial=0, label="Pairs in this handover")
    fitting_notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}), label="Fitting notes")


CollectionLineFormSet = formset_factory(CollectionLineForm, extra=0)


class CollectionDateCorrectionForm(StyledFormMixin, forms.Form):
    corrected_collected_at = forms.DateTimeField(
        label="Correct collection date and time",
        input_formats=["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S%z"],
        widget=forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"}),
    )
    reason = forms.CharField(min_length=5, max_length=1000, widget=forms.Textarea(attrs={"rows": 3}))

    def clean_corrected_collected_at(self):
        from django.utils import timezone
        value = self.cleaned_data["corrected_collected_at"]
        if value > timezone.now():
            raise forms.ValidationError("A verified collection date cannot be in the future.")
        return value


class CancellationForm(StyledFormMixin, forms.Form):
    reason = forms.CharField(widget=forms.Textarea(attrs={"rows": 4}), min_length=5)


class ExpiredOverrideForm(StyledFormMixin, forms.Form):
    reason = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 3}), label="Expired prescription override reason")
