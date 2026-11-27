from django import forms

from accounts.forms import StyledFormMixin
from accounts.models import CustomUser, StaffRole
from patients.forms import PatientSelectionMixin

from .models import Visit


class WalkInVisitForm(PatientSelectionMixin, StyledFormMixin, forms.ModelForm):
    patient_search = forms.CharField(label="Search patient", required=False, widget=forms.TextInput(attrs={"type": "search", "role": "combobox", "aria-autocomplete": "list", "aria-expanded": "false", "autocomplete": "off", "placeholder": "Patient number, name, or phone", "data-patient-search": "true"}))

    class Meta:
        model = Visit
        fields = ("patient", "practitioner", "chief_complaint", "notes")
        widgets = {"chief_complaint": forms.Textarea(attrs={"rows": 3}), "notes": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setup_patient_selection()
        self.fields["practitioner"].queryset = CustomUser.objects.filter(role__in=[StaffRole.OPTOMETRIST, StaffRole.OPHTHALMOLOGIST], is_active=True)
