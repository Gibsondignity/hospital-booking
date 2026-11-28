from django import forms
from django.contrib.auth.forms import AuthenticationForm, SetPasswordForm, UserCreationForm

from clinic.models import StaffProfile
from clinic.services import next_identifier, normalise_ghana_phone, valid_ghana_phone

from .models import CustomUser, StaffRole


class StyledFormMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            existing = field.widget.attrs.get("class", "")
            field.widget.attrs["class"] = f"form-control {existing}".strip()


class CustomAuthenticationForm(StyledFormMixin, AuthenticationForm):
    pass


class StaffUserCreationForm(StyledFormMixin, UserCreationForm):
    professional_title = forms.CharField(max_length=80, required=False)
    registration_number = forms.CharField(max_length=80, required=False)
    department = forms.CharField(max_length=80, required=False)

    class Meta(UserCreationForm.Meta):
        model = CustomUser
        fields = ("username", "first_name", "last_name", "email", "phone", "role")

    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        if not actor.is_superuser:
            self.fields["role"].choices = [
                (value, label) for value, label in StaffRole.choices
                if value not in {StaffRole.SYSTEM_ADMIN, StaffRole.CLINIC_ADMIN}
            ]

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get("role") in {"optometrist", "ophthalmologist"} and not cleaned_data.get("registration_number"):
            self.add_error("registration_number", "Clinical practitioners need a registration number.")
        return cleaned_data

    def save(self, commit=True):
        user = super().save(commit=commit)
        if commit:
            StaffProfile.objects.create(
                staff_id=next_identifier(key="staff", prefix="STF"),
                user=user,
                role=user.role,
                phone=user.phone,
                professional_title=self.cleaned_data.get("professional_title", ""),
                registration_number=self.cleaned_data.get("registration_number", ""),
                department=self.cleaned_data.get("department", ""),
            )
        return user


class StaffUserEditForm(StyledFormMixin, forms.ModelForm):
    professional_title = forms.CharField(max_length=80, required=False)
    registration_number = forms.CharField(max_length=80, required=False)
    department = forms.CharField(max_length=80, required=False)

    class Meta:
        model = CustomUser
        fields = ("first_name", "last_name", "username", "phone", "role", "is_active")
        widgets = {"is_active": forms.CheckboxInput(attrs={"class": "form-check-input"})}

    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        if not actor.is_superuser:
            self.fields["role"].choices = [
                (value, label) for value, label in StaffRole.choices
                if value not in {StaffRole.SYSTEM_ADMIN, StaffRole.CLINIC_ADMIN}
            ]
        profile = getattr(self.instance, "staff_profile", None)
        if profile:
            for field in ("professional_title", "registration_number", "department"):
                self.fields[field].initial = getattr(profile, field)
        if self.instance.pk:
            self.fields["role"].widget.attrs.update({"data-confirm-sensitive": "true", "data-initial-value": self.instance.role})
            self.fields["is_active"].widget.attrs.update({"data-confirm-sensitive": "true", "data-initial-checked": "true" if self.instance.is_active else "false"})

    def clean_phone(self):
        value = self.cleaned_data["phone"].strip()
        if not value:
            return ""
        normalized = normalise_ghana_phone(value)
        if not valid_ghana_phone(normalized):
            raise forms.ValidationError("Enter a valid Ghana mobile number, such as 024 123 4567.")
        return normalized

    def clean(self):
        cleaned = super().clean()
        role = cleaned.get("role")
        registration = cleaned.get("registration_number", "")
        profile = getattr(self.instance, "staff_profile", None)
        if not registration and profile:
            registration = profile.registration_number
        if role in {StaffRole.OPTOMETRIST, StaffRole.OPHTHALMOLOGIST} and not registration:
            self.add_error("registration_number", "Clinical practitioners need a registration number.")
        return cleaned


class ForgotPasswordRequestForm(StyledFormMixin, forms.Form):
    username = forms.CharField(label="Username", max_length=150, widget=forms.TextInput(attrs={"autocomplete": "username"}))


class RecoveryCodeForm(StyledFormMixin, forms.Form):
    code = forms.RegexField(
        regex=r"^\d{8}$",
        label="SMS code",
        error_messages={"invalid": "Enter the 8-digit code."},
        widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "one-time-code", "maxlength": "8"}),
    )


class RecoverySetPasswordForm(StyledFormMixin, SetPasswordForm):
    pass


class PhoneEnrollmentForm(StyledFormMixin, forms.Form):
    phone = forms.CharField(label="Recovery phone number", max_length=30, widget=forms.TextInput(attrs={"type": "tel", "autocomplete": "tel", "placeholder": "024 123 4567"}))
    current_password = forms.CharField(label="Current password", widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))

    def __init__(self, *args, user, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_phone(self):
        normalized = normalise_ghana_phone(self.cleaned_data["phone"])
        if not valid_ghana_phone(normalized):
            raise forms.ValidationError("Enter a valid Ghana mobile number, such as 024 123 4567.")
        return normalized

    def clean_current_password(self):
        password = self.cleaned_data["current_password"]
        if not self.user.check_password(password):
            raise forms.ValidationError("Enter your current password to continue.")
        return password
