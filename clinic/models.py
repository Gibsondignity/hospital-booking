"""Clinic configuration, staff profiles and privacy-conscious audit events."""

from django.conf import settings
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone
from datetime import time
from uuid import uuid4

from accounts.models import StaffRole


class ClinicConfiguration(models.Model):
    name = models.CharField(max_length=180)
    logo = models.ImageField(upload_to="clinic/branding/", blank=True, null=True)
    address = models.CharField(max_length=255)
    region = models.CharField(max_length=100, blank=True)
    city = models.CharField(max_length=100, blank=True)
    phone = models.CharField(max_length=20)
    alternative_phone = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)
    website = models.URLField(blank=True)
    currency = models.CharField(max_length=3, default="GHS")
    timezone = models.CharField(max_length=50, default="Africa/Accra")
    receipt_prefix = models.CharField(max_length=12, default="RCP")
    patient_number_prefix = models.CharField(max_length=12, default="EC")
    appointment_number_prefix = models.CharField(max_length=12, default="APT")
    visit_number_prefix = models.CharField(max_length=12, default="VIS")
    appointment_duration_minutes = models.PositiveSmallIntegerField(default=30)
    default_prescription_validity_days = models.PositiveSmallIntegerField(default=365)
    sms_sender_name = models.CharField(max_length=30, blank=True)
    glasses_renewal_sms_enabled = models.BooleanField(default=False)
    glasses_renewal_reminder_time = models.TimeField(default=time(9, 0))
    glasses_renewal_catch_up_days = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Clinic configuration"
        verbose_name_plural = "Clinic configuration"
        constraints = [models.UniqueConstraint(fields=["is_active"], condition=models.Q(is_active=True), name="clinic_single_active_configuration")]

    def __str__(self):
        return self.name

    @classmethod
    def active(cls):
        return cls.objects.filter(is_active=True).first()


class StaffProfile(models.Model):
    class EmploymentStatus(models.TextChoices):
        ACTIVE = "active", "Active"
        ON_LEAVE = "on_leave", "On leave"
        SUSPENDED = "suspended", "Suspended"
        TERMINATED = "terminated", "Terminated"

    staff_id = models.CharField(max_length=24, unique=True)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="staff_profile")
    role = models.CharField(max_length=24, choices=StaffRole.choices, db_index=True)
    phone = models.CharField(max_length=20, blank=True)
    professional_title = models.CharField(max_length=80, blank=True)
    registration_number = models.CharField(max_length=80, blank=True)
    department = models.CharField(max_length=80, blank=True)
    employment_status = models.CharField(max_length=16, choices=EmploymentStatus.choices, default=EmploymentStatus.ACTIVE)
    is_active = models.BooleanField(default=True)
    date_joined = models.DateField(default=timezone.localdate)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["user__first_name", "user__last_name", "staff_id"]

    def __str__(self):
        return f"{self.staff_id} · {self.user}"

    def clean(self):
        if self.role in {StaffRole.OPTOMETRIST, StaffRole.OPHTHALMOLOGIST} and not self.registration_number:
            raise ValidationError({"registration_number": "Clinical practitioners need a registration number."})

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)
        if self.user.role != self.role:
            self.user.role = self.role
            self.user.save(update_fields=["role"])
        role_group_names = set(StaffRole.values)
        self.user.groups.remove(*self.user.groups.filter(name__in=role_group_names))
        group, _ = Group.objects.get_or_create(name=self.role)
        self.user.groups.add(group)


class IdentifierSequence(models.Model):
    """Independent business-number counters; never expose database primary keys."""

    key = models.CharField(max_length=32, unique=True)
    next_value = models.PositiveBigIntegerField(default=1)

    def __str__(self):
        return f"{self.key}: {self.next_value}"


class AuditLog(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="audit_events")
    action = models.CharField(max_length=80, db_index=True)
    resource_type = models.CharField(max_length=80, db_index=True)
    resource_id = models.CharField(max_length=80, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-timestamp"]
        permissions = [("view_clinic_audit", "Can view clinic audit history")]

    def __str__(self):
        return f"{self.action} · {self.resource_type} · {self.timestamp:%Y-%m-%d %H:%M}"


class SMSOutboxMessage(models.Model):
    """Transactional outbox for patient messages; message body and recipient stay private."""

    class Event(models.TextChoices):
        PATIENT_WELCOME = "patient_welcome", "Patient registration welcome"
        GLASSES_RENEWAL = "glasses_renewal", "Glasses renewal reminder"
        APPOINTMENT_REQUEST_ACK = "appointment_request_ack", "Appointment request acknowledgement"
        APPOINTMENT_REQUEST_NOTICE = "appointment_request_notice", "New appointment request staff notice"
        APPOINTMENT_CONFIRMED = "appointment_confirmed", "Appointment confirmation"
        APPOINTMENT_CANCELLED = "appointment_cancelled", "Appointment cancellation"
        SECURITY_CODE = "security_code", "Account security code"

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        SENDING = "sending", "Sending"
        ACCEPTED = "accepted", "Accepted by provider"
        DELIVERED = "delivered", "Delivered"
        REJECTED = "rejected", "Rejected"
        UNCERTAIN = "uncertain", "Needs reconciliation"
        SUPPRESSED = "suppressed", "Suppressed"

    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, null=True, blank=True, related_name="sms_messages")
    appointment_request = models.ForeignKey("appointment.AppointmentRequest", on_delete=models.PROTECT, null=True, blank=True, related_name="sms_messages")
    appointment = models.ForeignKey("appointment.Appointment", on_delete=models.PROTECT, null=True, blank=True, related_name="sms_messages")
    security_challenge = models.ForeignKey("clinic.SecurityCodeChallenge", on_delete=models.PROTECT, null=True, blank=True, related_name="sms_messages")
    renewal_due_date = models.DateField(null=True, blank=True, db_index=True)
    event = models.CharField(max_length=40, choices=Event.choices)
    event_key = models.CharField(max_length=100, unique=True)
    recipient = models.CharField(max_length=24, blank=True)
    message = models.TextField(blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.QUEUED, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    provider = models.CharField(max_length=32, default="arkesel")
    provider_reference = models.CharField(max_length=128, blank=True, db_index=True)
    next_attempt_at = models.DateTimeField(null=True, blank=True, db_index=True)
    claim_token = models.UUIDField(null=True, blank=True)
    claim_expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    last_error = models.CharField(max_length=240, blank=True)
    suppressed_reason = models.CharField(max_length=240, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        permissions = [
            ("view_clinic_sms_history", "Can view clinic SMS communication history"),
            ("reconcile_clinic_sms", "Can reconcile uncertain clinic SMS messages"),
        ]
        indexes = [models.Index(fields=["status", "next_attempt_at", "created_at"], name="clinic_sms_due_idx")]

    @property
    def masked_recipient(self):
        if len(self.recipient) < 7:
            return "••••"
        return f"{self.recipient[:4]}••••{self.recipient[-3:]}"

    def __str__(self):
        return f"{self.event} · {self.status} · {self.created_at:%Y-%m-%d %H:%M}"


class SMSDeliveryReport(models.Model):
    """An Arkesel delivery callback accepted only after signature verification."""

    message = models.ForeignKey(SMSOutboxMessage, on_delete=models.CASCADE, related_name="delivery_reports")
    provider_event_id = models.CharField(max_length=128, unique=True)
    provider_status = models.CharField(max_length=32)
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-received_at"]

    def __str__(self):
        return f"{self.provider_status} · {self.received_at:%Y-%m-%d %H:%M}"


class SecurityCodeChallenge(models.Model):
    """Short-lived SMS verification challenge; only the slow hash of its code is stored."""

    class Purpose(models.TextChoices):
        PASSWORD_RESET = "password_reset", "Password reset"
        PHONE_VERIFICATION = "phone_verification", "Recovery phone verification"

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="security_code_challenges")
    purpose = models.CharField(max_length=24, choices=Purpose.choices, db_index=True)
    phone = models.CharField(max_length=24)
    code_hash = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    expires_at = models.DateTimeField(db_index=True)
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    code_verified_at = models.DateTimeField(null=True, blank=True)
    used_at = models.DateTimeField(null=True, blank=True)
    invalidated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["user", "purpose", "created_at"], name="clinic_code_user_purpose_idx")]

    def __str__(self):
        return f"{self.purpose} security challenge"


class MessagingSecuritySettings(models.Model):
    """Administrator-managed SMS destination and server-side throttle limits."""

    appointment_notification_phone = models.CharField(max_length=24, blank=True)
    login_max_attempts = models.PositiveSmallIntegerField(default=5)
    login_window_minutes = models.PositiveSmallIntegerField(default=15)
    login_cooldown_minutes = models.PositiveSmallIntegerField(default=15)
    public_form_max_submissions = models.PositiveSmallIntegerField(default=5)
    public_form_window_minutes = models.PositiveSmallIntegerField(default=15)
    public_form_cooldown_minutes = models.PositiveSmallIntegerField(default=30)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="messaging_security_changes")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(login_max_attempts__gte=3, login_max_attempts__lte=10), name="messaging_login_attempts_safe_range"),
            models.CheckConstraint(condition=models.Q(login_window_minutes__gte=5, login_window_minutes__lte=60), name="messaging_login_window_safe_range"),
            models.CheckConstraint(condition=models.Q(login_cooldown_minutes__gte=5, login_cooldown_minutes__lte=60), name="messaging_login_cooldown_safe_range"),
            models.CheckConstraint(condition=models.Q(public_form_max_submissions__gte=3, public_form_max_submissions__lte=20), name="messaging_public_attempts_safe_range"),
            models.CheckConstraint(condition=models.Q(public_form_window_minutes__gte=5, public_form_window_minutes__lte=60), name="messaging_public_window_safe_range"),
            models.CheckConstraint(condition=models.Q(public_form_cooldown_minutes__gte=5, public_form_cooldown_minutes__lte=120), name="messaging_public_cooldown_safe_range"),
        ]

    @classmethod
    def current(cls):
        settings_row, _created = cls.objects.get_or_create(pk=1)
        return settings_row

    def __str__(self):
        return "Messaging and security settings"


class SecurityThrottleBucket(models.Model):
    """Hashed key counters for login and public-form rate limits."""

    scope = models.CharField(max_length=24)
    key_digest = models.CharField(max_length=64)
    window_started_at = models.DateTimeField(default=timezone.now)
    attempt_count = models.PositiveSmallIntegerField(default=0)
    blocked_until = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["scope", "key_digest"], name="clinic_throttle_scope_digest_unique")]
        indexes = [models.Index(fields=["updated_at"], name="clinic_throttle_updated_idx")]

    def __str__(self):
        return f"{self.scope} throttle bucket"
