"""Formsets and helpers for the clinical consultation workspace."""

from django import forms
from accounts.forms import StyledFormMixin
from .models import (
    ClinicalExamination,
    Diagnosis,
    EyeglassPrescription,
    EyeFinding,
    EyeMeasurement,
    FollowUpRecommendation,
    Refraction,
    VisualAcuity,
)


class ClinicalSectionForm(StyledFormMixin, forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field.widget, forms.Textarea):
                field.widget.attrs.setdefault("rows", 2)
            if isinstance(field, forms.DateField):
                field.widget = forms.DateInput(
                    format="%Y-%m-%d",
                    attrs={"type": "date", "class": "form-control"},
                )


class HistoryForm(ClinicalSectionForm):
    class Meta:
        model = ClinicalExamination
        fields = (
            "chief_complaint",
            "complaint_duration",
            "affected_eye",
            "presenting_history",
            "previous_spectacle_use",
            "contact_lens_use",
            "previous_eye_condition",
            "previous_eye_surgery",
            "previous_eye_trauma",
            "current_eye_medication",
            "general_medication",
            "systemic_illness",
            "family_ocular_history",
            "additional_history",
        )


class AssessmentForm(ClinicalSectionForm):
    class Meta:
        model = ClinicalExamination
        fields = (
            "clinical_assessment",
            "clinical_impression",
            "clinical_notes",
            "practitioner_comments",
            "referral_required",
            "referred_to",
            "referral_facility",
            "referral_reason",
            "referral_urgency",
            "referral_notes",
        )


class VisualAcuityForm(ClinicalSectionForm):
    class Meta:
        model = VisualAcuity
        exclude = ("examination",)


class RefractionForm(ClinicalSectionForm):
    class Meta:
        model = Refraction
        exclude = ("examination", "stage")


class MeasurementForm(ClinicalSectionForm):
    class Meta:
        model = EyeMeasurement
        exclude = ("examination",)


class EyeFindingForm(ClinicalSectionForm):
    class Meta:
        model = EyeFinding
        exclude = ("examination", "eye")


class PrescriptionForm(ClinicalSectionForm):
    class Meta:
        model = EyeglassPrescription
        exclude = (
            "prescription_number",
            "patient",
            "visit",
            "examination",
            "prescriber",
            "status",
            "finalized_at",
        )


class FollowUpForm(ClinicalSectionForm):
    class Meta:
        model = FollowUpRecommendation
        exclude = ("examination", "patient", "completed_at")


class DiagnosisForm(StyledFormMixin, forms.Form):
    diagnosis = forms.ModelChoiceField(
        queryset=Diagnosis.objects.none(),
        required=False,
        label="Diagnosis catalogue",
    )
    custom_name = forms.CharField(
        max_length=180,
        required=False,
        label="Or add a custom diagnosis",
    )
    is_primary = forms.BooleanField(required=False, initial=True, label="Primary diagnosis")
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["diagnosis"].queryset = Diagnosis.objects.filter(is_active=True).order_by("name")

    def clean(self):
        cleaned = super().clean()
        if bool(cleaned.get("diagnosis")) == bool(cleaned.get("custom_name", "").strip()):
            raise forms.ValidationError("Select a catalogue diagnosis or enter one custom diagnosis.")
        return cleaned


class ExaminationAmendmentForm(StyledFormMixin, forms.Form):
    reason = forms.CharField(
        label="Correction reason",
        min_length=5,
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3}),
    )


class PatientSummaryReleaseForm(StyledFormMixin, forms.Form):
    include_visual_acuity = forms.BooleanField(required=False, label="Visual acuity")
    include_final_refraction = forms.BooleanField(required=False, label="Final refraction")
    include_measurements = forms.BooleanField(required=False, label="Measurements")
    include_eye_findings = forms.BooleanField(required=False, label="Eye findings")
    include_diagnoses = forms.BooleanField(required=False, label="Diagnoses")
    patient_message = forms.CharField(
        required=False,
        max_length=1000,
        label="Message for the patient",
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": "Optional explanation written for the patient."}),
    )
