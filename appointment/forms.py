from django import forms
from django.utils import timezone

from accounts.forms import StyledFormMixin
from accounts.models import CustomUser, StaffRole
from patients.forms import PatientSelectionMixin

from clinic.services import normalise_ghana_phone, valid_ghana_phone

from .models import Appointment, AppointmentRequest


class AppointmentRequestForm(forms.ModelForm):
    class Meta:
        model = AppointmentRequest
        fields = ("contact_name", "phone", "email", "preferred_service", "preferred_date", "preferred_time")
        widgets = {
            "preferred_date": forms.DateInput(attrs={"type": "date"}),
            "preferred_time": forms.TimeInput(attrs={"type": "time"}),
            "preferred_service": forms.TextInput(attrs={"placeholder": "What would you like an appointment for?"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["preferred_time"].required = False
        self.fields["email"].required = False
        self.fields["preferred_date"].widget.attrs["min"] = timezone.localdate().isoformat()

    def clean_phone(self):
        phone = normalise_ghana_phone(self.cleaned_data["phone"])
        if not valid_ghana_phone(phone):
            raise forms.ValidationError("Enter a valid Ghana phone number.")
        return phone

    def clean_preferred_date(self):
        preferred_date = self.cleaned_data["preferred_date"]
        if preferred_date < timezone.localdate():
            raise forms.ValidationError("Choose today or a future date.")
        return preferred_date


class RequestAppointmentForm(StyledFormMixin, forms.Form):
    appointment_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    appointment_time = forms.TimeField(widget=forms.TimeInput(attrs={"type": "time"}))
    practitioner = forms.ModelChoiceField(queryset=CustomUser.objects.none(), required=False, empty_label="Assign later")
    appointment_type = forms.ChoiceField(choices=Appointment.AppointmentType.choices)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["practitioner"].queryset = CustomUser.objects.filter(role__in=[StaffRole.OPTOMETRIST, StaffRole.OPHTHALMOLOGIST], is_active=True)
        self.fields["appointment_date"].widget.attrs["min"] = timezone.localdate().isoformat()

    def clean(self):
        cleaned = super().clean()
        day, time, practitioner = cleaned.get("appointment_date"), cleaned.get("appointment_time"), cleaned.get("practitioner")
        if day and day < timezone.localdate():
            self.add_error("appointment_date", "Appointments cannot be scheduled in the past.")
        if practitioner and day and time and Appointment.objects.filter(
            practitioner=practitioner, appointment_date=day, appointment_time=time,
        ).exclude(status=Appointment.Status.CANCELLED).exists():
            self.add_error("appointment_time", "That practitioner already has an appointment at this time. Choose another slot.")
        return cleaned


class AppointmentForm(PatientSelectionMixin, StyledFormMixin, forms.ModelForm):
    patient_search = forms.CharField(label="Search patient", required=False, widget=forms.TextInput(attrs={"type": "search", "role": "combobox", "aria-autocomplete": "list", "aria-expanded": "false", "autocomplete": "off", "placeholder": "Patient number, name, or phone", "data-patient-search": "true"}))

    class Meta:
        model = Appointment
        fields = ("patient", "appointment_date", "appointment_time", "practitioner", "appointment_type", "reason", "notes")
        widgets = {"appointment_date": forms.DateInput(attrs={"type": "date"}), "appointment_time": forms.TimeInput(attrs={"type": "time"}), "reason": forms.Textarea(attrs={"rows": 3}), "notes": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setup_patient_selection()
        self.fields["practitioner"].queryset = CustomUser.objects.filter(role__in=[StaffRole.OPTOMETRIST, StaffRole.OPHTHALMOLOGIST], is_active=True)
        self.fields["appointment_date"].widget.attrs["min"] = timezone.localdate().isoformat()

    def clean(self):
        cleaned_data = super().clean()
        practitioner = cleaned_data.get("practitioner")
        day = cleaned_data.get("appointment_date")
        time = cleaned_data.get("appointment_time")
        if practitioner and day and time:
            existing = Appointment.objects.filter(practitioner=practitioner, appointment_date=day, appointment_time=time).exclude(status=Appointment.Status.CANCELLED).exclude(pk=self.instance.pk)
            if existing.exists():
                raise forms.ValidationError("The practitioner already has an appointment at this time.")
        return cleaned_data
