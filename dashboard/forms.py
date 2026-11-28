from django import forms

from accounts.forms import StyledFormMixin
from clinic.models import MessagingSecuritySettings
from clinic.services import normalise_ghana_phone, valid_ghana_phone


class MessagingSecuritySettingsForm(StyledFormMixin, forms.ModelForm):
    login_max_attempts = forms.IntegerField(label="Failed login attempts", help_text="Minimum 3, maximum 10 failed attempts per IP and normalized username.", min_value=3, max_value=10)
    login_window_minutes = forms.IntegerField(label="Login attempt window (minutes)", help_text="Minimum 5, maximum 60 minutes.", min_value=5, max_value=60)
    login_cooldown_minutes = forms.IntegerField(label="Login cooldown (minutes)", help_text="Minimum 5, maximum 60 minutes.", min_value=5, max_value=60)
    public_form_max_submissions = forms.IntegerField(label="Public and recovery submissions allowed", help_text="Minimum 3, maximum 20 submissions per IP and valid phone, username, or account identity where available. Includes appointment and password recovery requests.", min_value=3, max_value=20)
    public_form_window_minutes = forms.IntegerField(label="Public form window (minutes)", help_text="Minimum 5, maximum 60 minutes.", min_value=5, max_value=60)
    public_form_cooldown_minutes = forms.IntegerField(label="Public form cooldown (minutes)", help_text="Minimum 5, maximum 120 minutes.", min_value=5, max_value=120)

    class Meta:
        model = MessagingSecuritySettings
        fields = (
            "appointment_notification_phone",
            "login_max_attempts",
            "login_window_minutes",
            "login_cooldown_minutes",
            "public_form_max_submissions",
            "public_form_window_minutes",
            "public_form_cooldown_minutes",
        )
        labels = {
            "appointment_notification_phone": "Appointment request notification number",
            "login_max_attempts": "Failed login attempts",
            "login_window_minutes": "Login attempt window (minutes)",
            "login_cooldown_minutes": "Login cooldown (minutes)",
            "public_form_max_submissions": "Public and recovery submissions allowed",
            "public_form_window_minutes": "Public form window (minutes)",
            "public_form_cooldown_minutes": "Public form cooldown (minutes)",
        }
        help_texts = {
            "appointment_notification_phone": "Optional. Use a Ghana mobile number; it is saved in international format. Leave blank to keep staff SMS notifications unconfigured.",
            "login_max_attempts": "Minimum 3, maximum 10 failed attempts per IP and normalized username.",
            "login_window_minutes": "Minimum 5, maximum 60 minutes.",
            "login_cooldown_minutes": "Minimum 5, maximum 60 minutes.",
            "public_form_max_submissions": "Minimum 3, maximum 20 submissions per IP and valid phone, username, or account identity where available. Includes appointment and password recovery requests.",
            "public_form_window_minutes": "Minimum 5, maximum 60 minutes.",
            "public_form_cooldown_minutes": "Minimum 5, maximum 120 minutes.",
        }
        widgets = {"appointment_notification_phone": forms.TextInput(attrs={"type": "tel", "autocomplete": "tel", "placeholder": "024 123 4567"})}

    def clean_appointment_notification_phone(self):
        value = self.cleaned_data["appointment_notification_phone"].strip()
        if not value:
            return ""
        normalized = normalise_ghana_phone(value)
        if not valid_ghana_phone(normalized):
            raise forms.ValidationError("Enter a valid Ghana number, such as 024 123 4567 or +233 24 123 4567.")
        return normalized
