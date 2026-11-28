from datetime import timedelta

from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.hashers import check_password
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods

from clinic.auth import clinic_permission_required
from clinic.models import SecurityCodeChallenge, StaffProfile
from clinic.services import (
    allow_recovery_submission,
    clear_login_failures,
    login_is_throttled,
    log_event,
    normalise_ghana_phone,
    next_identifier,
    record_failed_login,
    valid_ghana_phone,
)
from clinic.sms import derive_security_code, enqueue_security_code
from dashboard.modal import form_saved_response, render_dashboard_form

from .forms import (
    CustomAuthenticationForm,
    ForgotPasswordRequestForm,
    PhoneEnrollmentForm,
    RecoveryCodeForm,
    RecoverySetPasswordForm,
    StaffUserCreationForm,
    StaffUserEditForm,
)
from .models import CustomUser, StaffRole


def login_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard:home")
    form = CustomAuthenticationForm(request, data=request.POST or None)
    if request.method == "POST":
        username = request.POST.get("username", "")
        if login_is_throttled(request, username):
            form = CustomAuthenticationForm(request, data=request.POST)
            form.add_error(None, "Please enter a correct username and password.")
        elif form.is_valid():
            clear_login_failures(request, username)
            login(request, form.get_user())
            destination = request.GET.get("next")
            if destination and url_has_allowed_host_and_scheme(destination, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
                return redirect(destination)
            return redirect("dashboard:home")
        else:
            record_failed_login(request, username)
    return render(request, "accounts/login.html", {"form": form})


@login_required
def profile(request):
    return render(request, "accounts/profile.html")


def forgot_password(request):
    if request.user.is_authenticated:
        return redirect("accounts:profile")
    form = ForgotPasswordRequestForm(request.POST or None)
    if request.method == "POST":
        identity = request.POST.get("username", "").strip()
        user = CustomUser.objects.filter(username__iexact=identity).first() if identity else None
        phone = user.phone if user and user.phone_verified_at else ""
        allowed = allow_recovery_submission(request, identity, phone, phase="request")
        eligible = bool(user and user.is_active and user.phone_verified_at and valid_ghana_phone(user.phone))
        now = timezone.now()
        recent_challenge = SecurityCodeChallenge.objects.filter(
            user=user,
            purpose=SecurityCodeChallenge.Purpose.PASSWORD_RESET,
            created_at__gt=now - timedelta(seconds=60),
        ).exists() if user else False
        request.session.pop("password_recovery_challenge", None)
        request.session.pop("password_recovery_verified_challenge", None)
        if allowed and eligible and not recent_challenge:
            with transaction.atomic():
                challenge = enqueue_security_code(
                    user=user,
                    purpose=SecurityCodeChallenge.Purpose.PASSWORD_RESET,
                    phone=user.phone,
                )
                request.session["password_recovery_challenge"] = str(challenge.pk)
                log_event(actor=None, action="account_recovery.code_queued", resource=challenge, metadata={"purpose": challenge.purpose})
        return redirect("accounts:recovery_code")
    return render(request, "accounts/forgot_password.html", {"form": form})


def recovery_code(request):
    if request.user.is_authenticated:
        return redirect("accounts:profile")
    form = RecoveryCodeForm(request.POST or None)
    challenge_id = request.session.get("password_recovery_challenge", "")
    if request.method == "POST":
        challenge = SecurityCodeChallenge.objects.filter(
            pk=challenge_id,
            purpose=SecurityCodeChallenge.Purpose.PASSWORD_RESET,
            code_verified_at__isnull=True,
            user__is_active=True,
        ).select_related("user").first() if challenge_id else None
        allowed = allow_recovery_submission(
            request,
            challenge.user.username if challenge else "",
            challenge.phone if challenge else "",
            phase="verify",
        )
        now = timezone.now()
        if allowed and form.is_valid() and challenge:
            with transaction.atomic():
                locked = SecurityCodeChallenge.objects.select_for_update().select_related("user").filter(pk=challenge.pk).first()
                if (
                    locked
                    and locked.user.is_active
                    and locked.used_at is None
                    and locked.invalidated_at is None
                    and locked.expires_at > now
                    and locked.failed_attempts < 5
                    and locked.code_verified_at is None
                    and locked.phone == normalise_ghana_phone(locked.user.phone)
                    and locked.user.phone_verified_at
                ):
                    if check_password(form.cleaned_data["code"], locked.code_hash):
                        locked.code_verified_at = now
                        locked.save(update_fields=["code_verified_at"])
                        request.session["password_recovery_verified_challenge"] = str(locked.pk)
                        return redirect("accounts:recovery_set_password")
                    locked.failed_attempts += 1
                    if locked.failed_attempts >= 5:
                        locked.invalidated_at = now
                    locked.save(update_fields=["failed_attempts", "invalidated_at"])
        form.add_error(None, "That code could not be verified. Request another code and wait for the security cooldown before trying again.")
    return render(request, "accounts/recovery_code.html", {"form": form})


def recovery_set_password(request):
    if request.user.is_authenticated:
        return redirect("accounts:profile")
    challenge_id = request.session.get("password_recovery_verified_challenge", "")
    challenge = SecurityCodeChallenge.objects.filter(
        pk=challenge_id,
        purpose=SecurityCodeChallenge.Purpose.PASSWORD_RESET,
        used_at__isnull=True,
        invalidated_at__isnull=True,
        code_verified_at__isnull=False,
        expires_at__gt=timezone.now(),
        user__is_active=True,
        user__phone_verified_at__isnull=False,
    ).select_related("user").first() if challenge_id else None
    if not challenge:
        request.session.pop("password_recovery_verified_challenge", None)
        return redirect("accounts:forgot_password")
    form = RecoverySetPasswordForm(challenge.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            locked = SecurityCodeChallenge.objects.select_for_update().select_related("user").filter(
                pk=challenge.pk,
                used_at__isnull=True,
                invalidated_at__isnull=True,
                code_verified_at__isnull=False,
                expires_at__gt=timezone.now(),
                user__is_active=True,
            ).first()
            if not locked or locked.phone != normalise_ghana_phone(locked.user.phone) or not locked.user.phone_verified_at:
                request.session.pop("password_recovery_verified_challenge", None)
                return redirect("accounts:forgot_password")
            user = locked.user
            user.set_password(form.cleaned_data["new_password1"])
            user.save(update_fields=["password"])
            locked.used_at = timezone.now()
            locked.save(update_fields=["used_at"])
            SecurityCodeChallenge.objects.filter(
                user=user,
                purpose=SecurityCodeChallenge.Purpose.PASSWORD_RESET,
                used_at__isnull=True,
                invalidated_at__isnull=True,
            ).exclude(pk=locked.pk).update(invalidated_at=timezone.now())
            log_event(actor=None, action="account_recovery.password_reset", resource=user, metadata={"method": "verified_sms"})
        request.session.pop("password_recovery_challenge", None)
        request.session.pop("password_recovery_verified_challenge", None)
        return redirect("accounts:recovery_complete")
    return render(request, "accounts/recovery_set_password.html", {"form": form})


def recovery_complete(request):
    return render(request, "accounts/recovery_complete.html")


@login_required
@require_http_methods(["GET", "POST"])
def profile_phone_enroll(request):
    form = PhoneEnrollmentForm(request.POST or None, user=request.user)
    allowed = True
    if request.method == "POST":
        allowed = allow_recovery_submission(request, request.user.username, request.POST.get("phone", ""), phase="phone_enroll")
        if not allowed:
            messages.info(request, "Too many verification requests. Wait for the security cooldown before trying again.")
    if request.method == "POST" and allowed and form.is_valid():
        candidate = form.cleaned_data["phone"]
        recent = SecurityCodeChallenge.objects.filter(
            user=request.user,
            purpose=SecurityCodeChallenge.Purpose.PHONE_VERIFICATION,
            created_at__gt=timezone.now() - timedelta(seconds=60),
            used_at__isnull=True,
        ).order_by("-created_at").first()
        if recent:
            if recent.phone != candidate:
                messages.info(request, "A verification code was requested recently. Wait one minute before requesting another.")
                return redirect("accounts:profile_phone_verify")
            challenge = recent
        else:
            with transaction.atomic():
                challenge = enqueue_security_code(
                    user=request.user,
                    purpose=SecurityCodeChallenge.Purpose.PHONE_VERIFICATION,
                    phone=candidate,
                )
                log_event(actor=request.user, action="staff.recovery_phone_verification_requested", resource=request.user, metadata={"phone": candidate})
        request.session["phone_verification_challenge"] = str(challenge.pk)
        messages.info(request, "A verification code has been queued. Enter the code sent to the requested phone number.")
        return redirect("accounts:profile_phone_verify")
    return render_dashboard_form(request, "shared/form.html", {
        "form": form,
        "page_title": "Verify recovery phone",
        "section_title": "Enroll a recovery phone",
        "section_description": "Your phone is saved for account recovery only after you enter its SMS verification code.",
        "submit_label": "Send verification code",
    })


@login_required
@require_http_methods(["GET", "POST"])
def profile_phone_verify(request):
    challenge_id = request.session.get("phone_verification_challenge", "")
    challenge = SecurityCodeChallenge.objects.filter(
        pk=challenge_id,
        user=request.user,
        purpose=SecurityCodeChallenge.Purpose.PHONE_VERIFICATION,
        used_at__isnull=True,
        invalidated_at__isnull=True,
        expires_at__gt=timezone.now(),
    ).first() if challenge_id else None
    if not challenge:
        challenge = SecurityCodeChallenge.objects.filter(
            user=request.user,
            purpose=SecurityCodeChallenge.Purpose.PHONE_VERIFICATION,
            used_at__isnull=True,
            invalidated_at__isnull=True,
            expires_at__gt=timezone.now(),
        ).order_by("-created_at").first()
    form = RecoveryCodeForm(request.POST or None)
    if request.method == "POST":
        allowed = allow_recovery_submission(
            request,
            request.user.username,
            challenge.phone if challenge else request.user.phone,
            phase="phone_verify",
        )
        if allowed and form.is_valid() and challenge:
            with transaction.atomic():
                locked = SecurityCodeChallenge.objects.select_for_update().filter(pk=challenge.pk, user=request.user).first()
                now = timezone.now()
                if locked and locked.used_at is None and locked.invalidated_at is None and locked.expires_at > now and locked.failed_attempts < 5:
                    if check_password(form.cleaned_data["code"], locked.code_hash):
                        user = CustomUser.objects.select_for_update().get(pk=request.user.pk)
                        old_phone = user.phone
                        user.phone = locked.phone
                        user.phone_verified_at = now
                        user.save(update_fields=["phone", "phone_verified_at"])
                        profile = StaffProfile.objects.filter(user=user).first()
                        if profile and profile.phone != user.phone:
                            profile.phone = user.phone
                            profile.save(update_fields=["phone", "updated_at"])
                        locked.used_at = now
                        locked.save(update_fields=["used_at"])
                        SecurityCodeChallenge.objects.filter(user=user, purpose=SecurityCodeChallenge.Purpose.PHONE_VERIFICATION, used_at__isnull=True, invalidated_at__isnull=True).exclude(pk=locked.pk).update(invalidated_at=now)
                        log_event(actor=user, action="staff.recovery_phone_verified", resource=user, metadata={"old_phone": old_phone, "phone": user.phone})
                        request.session.pop("phone_verification_challenge", None)
                        messages.success(request, "Your recovery phone has been verified.")
                        return redirect("accounts:profile")
                    locked.failed_attempts += 1
                    if locked.failed_attempts >= 5:
                        locked.invalidated_at = now
                    locked.save(update_fields=["failed_attempts", "invalidated_at"])
        form.add_error(None, "That code could not be verified. Request a new code and wait for the security cooldown before trying again.")
    return render_dashboard_form(request, "accounts/phone_verify.html", {"form": form, "page_title": "Verify recovery phone"})


@clinic_permission_required("accounts.view_customuser")
def staff_list(request):
    query = request.GET.get("q", "").strip()
    role = request.GET.get("role", "").strip()
    status = request.GET.get("status", "").strip()
    staff = CustomUser.objects.select_related("staff_profile")
    if not request.user.is_superuser:
        staff = staff.filter(is_superuser=False).exclude(role__in=[StaffRole.SYSTEM_ADMIN, StaffRole.CLINIC_ADMIN])
    if query:
        staff = staff.filter(
            Q(first_name__icontains=query)
            | Q(last_name__icontains=query)
            | Q(username__icontains=query)
            | Q(phone__icontains=query)
        )
    if role in StaffRole.values:
        staff = staff.filter(role=role)
    if status == "active":
        staff = staff.filter(is_active=True)
    elif status == "inactive":
        staff = staff.filter(is_active=False)
    staff = staff.order_by("first_name", "last_name", "username")
    return render(request, "accounts/staff_list.html", {
        "staff_members": staff,
        "query": query,
        "selected_role": role,
        "selected_status": status,
        "role_choices": StaffRole.choices,
        "can_manage_accounts": bool(request.user.is_superuser or request.user.is_clinic_administrator),
    })


def _can_manage_staff(actor, target):
    if actor.is_superuser:
        return True
    return bool(
        actor.is_clinic_administrator
        and target.pk != actor.pk
        and not target.is_superuser
        and target.role not in {StaffRole.SYSTEM_ADMIN, StaffRole.CLINIC_ADMIN}
    )


@clinic_permission_required("accounts.view_customuser")
def staff_detail(request, pk):
    member = get_object_or_404(CustomUser.objects.select_related("staff_profile"), pk=pk)
    if not _can_manage_staff(request.user, member):
        return HttpResponseForbidden("You are not allowed to view this staff account.")
    return render_dashboard_form(request, "accounts/staff_detail.html", {
        "member": member,
        "page_title": "Staff account details",
        "modal_size": "md",
    })


@clinic_permission_required("accounts.add_customuser")
def staff_create(request):
    form = StaffUserCreationForm(request.POST or None, actor=request.user)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        log_event(actor=request.user, action="staff.created", resource=user, metadata={"role": user.role})
        messages.success(request, "Staff account created successfully.")
        return form_saved_response(request, "accounts:staff_list")
    return render_dashboard_form(request, "shared/form.html", {"form": form, "page_title": "Add staff member", "submit_label": "Create account"})


@clinic_permission_required("accounts.change_customuser")
@require_http_methods(["GET", "POST"])
def staff_edit(request, pk):
    member = get_object_or_404(CustomUser.objects.select_related("staff_profile"), pk=pk)
    if not _can_manage_staff(request.user, member):
        return HttpResponseForbidden("You are not allowed to edit this staff account.")
    form = StaffUserEditForm(request.POST or None, instance=member, actor=request.user)
    if request.method == "POST":
        with transaction.atomic():
            member = CustomUser.objects.select_for_update().select_related("staff_profile").get(pk=member.pk)
            before = {
                "first_name": member.first_name,
                "last_name": member.last_name,
                "username": member.username,
                "phone": member.phone,
                "role": member.role,
                "is_active": member.is_active,
            }
            form = StaffUserEditForm(request.POST, instance=member, actor=request.user)
            if form.is_valid():
                new_role = form.cleaned_data["role"]
                new_active = form.cleaned_data["is_active"]
                sensitive_change = new_role != before["role"] or new_active != before["is_active"]
                if sensitive_change and request.POST.get("sensitive_confirmation") != "yes":
                    form.add_error(None, "Confirm the role or active-status change before saving.")
                privileged_self = member.pk == request.user.pk and (request.user.is_superuser or request.user.is_clinic_administrator)
                if privileged_self and (new_role != before["role"] or not new_active):
                    form.add_error(None, "You cannot demote or deactivate your own administrator account.")
                active_superusers = list(CustomUser.objects.select_for_update().filter(is_superuser=True, is_active=True).order_by("pk").values_list("pk", flat=True))
                if member.is_superuser and before["is_active"] and not new_active and len(active_superusers) <= 1:
                    form.add_error("is_active", "The last active superuser cannot be deactivated.")
                if form.is_valid():
                    edited = form.save(commit=False)
                    if edited.phone != before["phone"]:
                        edited.phone_verified_at = None
                    edited.save()
                    profile = StaffProfile.objects.filter(user=edited).first()
                    profile_values = {
                        "role": edited.role,
                        "phone": edited.phone,
                        "is_active": edited.is_active,
                        "professional_title": form.cleaned_data.get("professional_title", ""),
                        "registration_number": form.cleaned_data.get("registration_number", ""),
                        "department": form.cleaned_data.get("department", ""),
                    }
                    profile_before = {
                        field: getattr(profile, field)
                        for field in ("professional_title", "registration_number", "department")
                    } if profile else {"professional_title": "", "registration_number": "", "department": ""}
                    if profile:
                        for field, value in profile_values.items():
                            setattr(profile, field, value)
                        profile.save()
                    else:
                        StaffProfile.objects.create(
                            staff_id=next_identifier(key="staff", prefix="STF"),
                            user=edited,
                            **profile_values,
                        )
                    after = {
                        "first_name": edited.first_name,
                        "last_name": edited.last_name,
                        "username": edited.username,
                        "phone": edited.phone,
                        "role": edited.role,
                        "is_active": edited.is_active,
                        "professional_title": profile_values["professional_title"],
                        "registration_number": profile_values["registration_number"],
                        "department": profile_values["department"],
                    }
                    before.update(profile_before)
                    changes = {field: {"before": before[field], "after": after[field]} for field in before if before[field] != after[field]}
                    if changes:
                        log_event(actor=request.user, action="staff.updated", resource=edited, metadata={"changes": changes})
                    messages.success(request, "Staff account updated.")
                    return form_saved_response(request, "accounts:staff_list")
    return render_dashboard_form(request, "shared/form.html", {
        "form": form,
        "page_title": "Edit staff account",
        "section_title": member.get_full_name() or member.username,
        "section_description": "Role and active status changes require confirmation before saving.",
        "submit_label": "Save changes",
        "modal_size": "lg",
        "sensitive_confirmation": True,
    })
