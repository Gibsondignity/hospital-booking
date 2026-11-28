from uuid import uuid4

from django import forms
from django.db.models import Q
from django.urls import reverse

from accounts.forms import StyledFormMixin
from clinic.services import normalise_ghana_phone

from .models import Patient, PatientMedicalHistory


class PatientForm(StyledFormMixin, forms.ModelForm):
    confirm_duplicate = forms.BooleanField(required=False, widget=forms.HiddenInput())
    registration_key = forms.UUIDField(required=False, widget=forms.HiddenInput())
    sms_opt_in = forms.BooleanField(
        required=False,
        label="Patient agrees to receive SMS updates and renewal reminders",
        help_text="The registration welcome and appointment messages requested by the patient are sent as transactional messages.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound and not self.instance.pk:
            self.initial.setdefault("registration_key", uuid4())

    class Meta:
        model = Patient
        fields = ("first_name", "middle_name", "last_name", "date_of_birth", "gender", "phone", "alternative_phone", "email", "sms_opt_in", "national_id", "occupation", "photograph", "address", "city", "region", "emergency_contact_name", "emergency_contact_relationship", "emergency_contact_phone")
        widgets = {"date_of_birth": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})}

    def clean(self):
        cleaned_data = super().clean()
        phone = cleaned_data.get("phone")
        first_name = cleaned_data.get("first_name")
        last_name = cleaned_data.get("last_name")
        birth_date = cleaned_data.get("date_of_birth")
        national_id = cleaned_data.get("national_id")
        if not phone or not first_name or not last_name or not birth_date:
            return cleaned_data
        phone = normalise_ghana_phone(phone)
        cleaned_data["phone"] = phone
        duplicates = Patient.objects.exclude(pk=self.instance.pk).filter(Q(phone=phone) | Q(first_name__iexact=first_name, last_name__iexact=last_name, date_of_birth=birth_date))
        if national_id:
            duplicates = duplicates | Patient.objects.exclude(pk=self.instance.pk).filter(national_id__iexact=national_id)
        if duplicates.exists() and not cleaned_data.get("confirm_duplicate"):
            self.duplicate_candidates = duplicates.distinct()
            raise forms.ValidationError("A similar patient already exists. Review the matching records and confirm before continuing.")
        return cleaned_data


class PatientMedicalHistoryForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = PatientMedicalHistory
        exclude = ("patient",)
        widgets = {field: forms.Textarea(attrs={"rows": 2}) for field in ("allergies", "existing_conditions", "current_medications", "previous_eye_surgery", "family_eye_disease_history", "other_notes")}


class PatientSelectionMixin:
    """Use one selected patient ID plus an accessible remote-search input."""

    def setup_patient_selection(self):
        lookup_widget = self.fields["patient_search"].widget
        lookup_widget.attrs.update({
            "hx-get": reverse("patients:lookup"),
            "hx-trigger": "input changed delay:300ms, search",
            "hx-target": "#patient-search-results",
            "hx-swap": "innerHTML",
            "aria-controls": "patient-search-results",
        })
        self.fields["patient"].queryset = Patient.objects.filter(is_active=True)
        self.fields["patient"].widget = forms.HiddenInput()
        raw_patient_id = self.data.get(self.add_prefix("patient")) if self.is_bound else self.initial.get("patient")
        selected = Patient.objects.filter(pk=raw_patient_id, is_active=True).first() if raw_patient_id else None
        self.selected_patient = selected
        if selected and not self.is_bound:
            self.initial["patient_search"] = f"{selected.full_name} · {selected.patient_number}"
        elif not self.is_bound:
            self.initial["patient_search"] = ""
