from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password
from django.core.management import call_command
from django.urls import reverse
from django.test import Client, RequestFactory, override_settings
from django.utils import timezone
from unittest.mock import patch

from accounts.models import StaffRole
from clinic.test_helpers import ClinicTestCase
from clinic.models import AuditLog, SecurityCodeChallenge, SecurityThrottleBucket, SMSOutboxMessage
from clinic.sms import derive_security_code, process_outbox_message
from clinic.services import SMSResult, _request_ip


class AuthenticationAndStaffTests(ClinicTestCase):
    def test_dashboard_requires_authentication(self):
        response = self.client.get(reverse("dashboard:home"))
        self.assertRedirects(response, f"{reverse('accounts:login')}?next={reverse('dashboard:home')}")

    def test_staff_login_uses_dashboard_default_and_keeps_valid_deep_link(self):
        response = self.client.post(reverse("accounts:login"), {"username": "receptionist", "password": "TestPass-482!"})
        self.assertRedirects(response, reverse("dashboard:home"))
        deep_link = f"{reverse('appointment:list')}?date=2026-12-03"
        client = Client()
        response = client.post(f"{reverse('accounts:login')}?next={deep_link}", {"username": "receptionist", "password": "TestPass-482!"})
        self.assertRedirects(response, deep_link)

    def test_internal_patient_route_redirects_anonymous_user(self):
        response = self.client.get(reverse("patients:list"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("accounts:login"), response.url)

    def test_login_rejects_external_redirect(self):
        response = self.client.post(f"{reverse('accounts:login')}?next=https://example.com/steal", {"username": "receptionist", "password": "TestPass-482!"})
        self.assertRedirects(response, reverse("dashboard:home"))

    def test_failed_login_attempts_are_limited_by_ip_and_normalized_username(self):
        login_url = reverse("accounts:login")
        first_client = Client()
        for _attempt in range(5):
            response = first_client.post(login_url, {"username": "SharedUser", "password": "wrong"}, REMOTE_ADDR="198.51.100.21")
            self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Please enter a correct username and password")

        ip_blocked = first_client.post(login_url, {"username": "receptionist", "password": "TestPass-482!"}, REMOTE_ADDR="198.51.100.21")
        self.assertEqual(ip_blocked.status_code, 200)
        self.assertFalse(ip_blocked.wsgi_request.user.is_authenticated)
        self.assertContains(ip_blocked, "Please enter a correct username and password")

        username_blocked_client = Client()
        username_blocked = username_blocked_client.post(
            login_url,
            {"username": "sHaReDuSeR", "password": "anything"},
            REMOTE_ADDR="198.51.100.22",
        )
        self.assertEqual(username_blocked.status_code, 200)
        self.assertContains(username_blocked, "Please enter a correct username and password")
        buckets = list(SecurityThrottleBucket.objects.values_list("key_digest", flat=True))
        self.assertTrue(buckets)
        self.assertNotIn("SharedUser", " ".join(buckets))

    def test_successful_login_clears_failed_attempt_buckets(self):
        login_url = reverse("accounts:login")
        client = Client()
        client.post(login_url, {"username": "receptionist", "password": "wrong"}, REMOTE_ADDR="198.51.100.23")
        response = client.post(login_url, {"username": "receptionist", "password": "TestPass-482!"}, REMOTE_ADDR="198.51.100.23")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(SecurityThrottleBucket.objects.count(), 0)

    def test_accountant_cannot_register_patients(self):
        self.client.force_login(self.accountant)
        response = self.client.get(reverse("patients:create"))
        self.assertEqual(response.status_code, 403)

    def test_receptionist_cannot_manage_staff(self):
        self.client.force_login(self.receptionist)
        self.assertEqual(self.client.get(reverse("accounts:staff_list")).status_code, 403)

    def test_administrator_can_view_staff(self):
        self.client.force_login(self.administrator)
        self.assertEqual(self.client.get(reverse("accounts:staff_list")).status_code, 200)

    def test_administrator_can_create_staff_profile(self):
        self.client.force_login(self.administrator)
        response = self.client.post(reverse("accounts:staff_create"), {"username": "newnurse", "first_name": "Esi", "last_name": "Nurse", "email": "esi@example.com", "phone": "0240000002", "role": StaffRole.NURSE, "professional_title": "Nurse", "registration_number": "", "department": "Nursing", "password1": "StrongClinicPass-947!", "password2": "StrongClinicPass-947!"})
        self.assertEqual(response.status_code, 302)
        user = get_user_model().objects.get(username="newnurse")
        self.assertEqual(user.staff_profile.role, StaffRole.NURSE)

    def test_administrator_can_view_details_and_edit_staff_with_confirmation(self):
        self.client.force_login(self.administrator)
        listing = self.client.get(reverse("accounts:staff_list"))
        self.assertContains(listing, "Actions")
        self.assertContains(listing, "Details")
        self.assertContains(listing, "Edit")
        self.assertEqual(self.client.get(reverse("accounts:staff_detail", args=[self.receptionist.pk])).status_code, 200)
        edit_url = reverse("accounts:staff_edit", args=[self.receptionist.pk])
        edit_page = self.client.get(edit_url)
        self.assertContains(edit_page, 'data-sensitive-confirmation="true"')
        self.assertContains(edit_page, 'data-confirm-sensitive="true"')

        data = {
            "first_name": "Ama", "last_name": "Reception", "username": "receptionist",
            "phone": "024 555 4321", "role": StaffRole.NURSE, "is_active": "on",
            "professional_title": "Nurse", "registration_number": "", "department": "Nursing",
        }
        missing_confirmation = self.client.post(edit_url, data)
        self.assertEqual(missing_confirmation.status_code, 200)
        self.receptionist.refresh_from_db()
        self.assertEqual(self.receptionist.role, StaffRole.RECEPTIONIST)

        data["sensitive_confirmation"] = "yes"
        response = self.client.post(edit_url, data)
        self.assertEqual(response.status_code, 302)
        self.receptionist.refresh_from_db()
        self.assertEqual(self.receptionist.role, StaffRole.NURSE)
        self.assertTrue(self.receptionist.staff_profile.is_active)
        event = AuditLog.objects.get(action="staff.updated", resource_id=str(self.receptionist.pk))
        self.assertEqual(event.actor, self.administrator)
        self.assertEqual(event.metadata["changes"]["role"]["before"], StaffRole.RECEPTIONIST)
        self.assertEqual(event.metadata["changes"]["role"]["after"], StaffRole.NURSE)

    def test_non_superuser_admin_cannot_manage_administrator_accounts_or_grant_admin_role(self):
        admin_staff = get_user_model().objects.create_user(username="otheradmin", password="TestPass-482!", role=StaffRole.SYSTEM_ADMIN)
        self.client.force_login(self.administrator)
        self.assertEqual(self.client.get(reverse("accounts:staff_edit", args=[admin_staff.pk])).status_code, 403)

        edit_url = reverse("accounts:staff_edit", args=[self.receptionist.pk])
        response = self.client.post(edit_url, {
            "first_name": "Ama", "last_name": "Reception", "username": "receptionist",
            "phone": "0245554321", "role": StaffRole.SYSTEM_ADMIN, "is_active": "on",
            "professional_title": "", "registration_number": "", "department": "",
            "sensitive_confirmation": "yes",
        })
        self.assertEqual(response.status_code, 200)
        self.receptionist.refresh_from_db()
        self.assertEqual(self.receptionist.role, StaffRole.RECEPTIONIST)
        self.assertFalse(self.receptionist.is_superuser)

    def test_superuser_can_manage_other_superuser_but_cannot_disable_self(self):
        User = get_user_model()
        actor = User.objects.create_superuser(username="rootadmin", email="root@example.com", password="TestPass-482!")
        target = User.objects.create_superuser(username="secondroot", email="second@example.com", password="TestPass-482!")
        self.client.force_login(actor)
        edit_url = reverse("accounts:staff_edit", args=[target.pk])
        self.assertEqual(self.client.get(edit_url).status_code, 200)
        data = {
            "first_name": "Second", "last_name": "Admin", "username": "secondroot",
            "phone": "", "role": StaffRole.RECEPTIONIST, "is_active": "on",
            "professional_title": "", "registration_number": "", "department": "",
        }
        self.assertEqual(self.client.post(edit_url, data).status_code, 302)
        target.refresh_from_db()
        self.assertTrue(target.is_superuser)
        self.assertEqual(target.first_name, "Second")

        own_url = reverse("accounts:staff_edit", args=[actor.pk])
        self.assertEqual(self.client.get(own_url).status_code, 200)
        self_response = self.client.post(own_url, {
            **data,
            "first_name": "Root",
            "last_name": "Admin",
            "username": "rootadmin",
            "is_active": "",
            "sensitive_confirmation": "yes",
        })
        self.assertEqual(self_response.status_code, 200)
        actor.refresh_from_db()
        self.assertTrue(actor.is_active)

    def test_forgot_password_queues_hash_only_code_and_resets_password(self):
        user = self.receptionist
        user.phone = "+233245554321"
        user.phone_verified_at = timezone.now()
        user.save(update_fields=["phone", "phone_verified_at"])
        old_session = Client()
        old_session.force_login(user)

        with patch("clinic.sms.submit_sms_work") as submit:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(reverse("accounts:forgot_password"), {"username": user.username}, REMOTE_ADDR="198.51.100.31")
        self.assertRedirects(response, reverse("accounts:recovery_code"))
        challenge = SecurityCodeChallenge.objects.get(user=user, purpose=SecurityCodeChallenge.Purpose.PASSWORD_RESET)
        queued = SMSOutboxMessage.objects.get(security_challenge=challenge)
        code = derive_security_code(challenge.pk)
        self.assertTrue(check_password(code, challenge.code_hash))
        self.assertEqual(queued.message, "")
        self.assertNotIn(code, queued.message)
        submit.assert_called_once_with(queued.pk)
        self.assertNotContains(self.client.get(reverse("accounts:recovery_code")), user.phone)
        with patch("clinic.sms.send_sms", return_value=SMSResult("accepted", "arkesel", "accepted", "recovery-123")) as send:
            process_outbox_message(queued.pk)
        self.assertEqual(send.call_args.kwargs["message"], f"Eye Solutions password reset code: {code}. It expires in 5 minutes. If you didn’t request it, ignore this message.")
        queued.refresh_from_db()
        self.assertEqual(queued.message, "")
        self.assertEqual(queued.status, SMSOutboxMessage.Status.ACCEPTED)

        response = self.client.post(reverse("accounts:recovery_code"), {"code": code}, REMOTE_ADDR="198.51.100.31")
        self.assertRedirects(response, reverse("accounts:recovery_set_password"))
        challenge.refresh_from_db()
        self.assertIsNotNone(challenge.code_verified_at)

        response = self.client.post(reverse("accounts:recovery_set_password"), {
            "new_password1": "EyeNewStrongPass-735!",
            "new_password2": "EyeNewStrongPass-735!",
        })
        self.assertRedirects(response, reverse("accounts:recovery_complete"))
        user.refresh_from_db()
        challenge.refresh_from_db()
        self.assertTrue(user.check_password("EyeNewStrongPass-735!"))
        self.assertIsNotNone(challenge.used_at)
        self.assertRedirects(old_session.get(reverse("accounts:profile")), f"{reverse('accounts:login')}?next={reverse('accounts:profile')}")

    def test_recovery_response_is_neutral_for_missing_and_unverified_accounts(self):
        response_missing = Client().post(reverse("accounts:forgot_password"), {"username": "not-a-real-user"}, REMOTE_ADDR="198.51.100.32", follow=True)
        response_unverified = Client().post(reverse("accounts:forgot_password"), {"username": self.receptionist.username}, REMOTE_ADDR="198.51.100.33", follow=True)
        self.assertEqual(response_missing.request["PATH_INFO"], reverse("accounts:recovery_code"))
        self.assertEqual(response_unverified.request["PATH_INFO"], reverse("accounts:recovery_code"))
        self.assertContains(response_missing, "this page gives the same response")
        self.assertContains(response_unverified, "this page gives the same response")
        self.assertNotContains(response_missing, "not-a-real-user")
        self.assertNotContains(response_unverified, self.receptionist.username)
        self.assertEqual(SMSOutboxMessage.objects.filter(event=SMSOutboxMessage.Event.SECURITY_CODE).count(), 0)

    def test_password_recovery_requests_are_throttled_by_normalized_identity(self):
        url = reverse("accounts:forgot_password")
        for index in range(5):
            response = Client().post(url, {"username": "NoSuchAccount"}, REMOTE_ADDR=f"198.51.100.{40 + index}")
            self.assertEqual(response.status_code, 302)
        bucket = SecurityThrottleBucket.objects.get(scope="rec_req_identity")
        self.assertEqual(bucket.attempt_count, 5)
        self.assertIsNotNone(bucket.blocked_until)
        blocked = Client().post(url, {"username": "nosuchaccount"}, REMOTE_ADDR="198.51.100.50")
        self.assertRedirects(blocked, reverse("accounts:recovery_code"))

    @override_settings(TRUSTED_PROXY_IPS=())
    def test_forwarded_ip_is_ignored_when_proxy_is_untrusted(self):
        request = RequestFactory().get("/", HTTP_X_FORWARDED_FOR="198.51.100.99", REMOTE_ADDR="203.0.113.20")
        self.assertEqual(_request_ip(request), "203.0.113.20")

    @override_settings(TRUSTED_PROXY_IPS=("10.0.0.8", "10.0.0.7"))
    def test_forwarded_ip_is_used_only_through_configured_trusted_proxies(self):
        request = RequestFactory().get("/", HTTP_X_FORWARDED_FOR="198.51.100.99, 10.0.0.7", REMOTE_ADDR="10.0.0.8")
        self.assertEqual(_request_ip(request), "198.51.100.99")

    def test_recovery_code_is_single_use_and_limited_to_five_failures(self):
        user = self.receptionist
        user.phone = "+233245554321"
        user.phone_verified_at = timezone.now()
        user.save(update_fields=["phone", "phone_verified_at"])
        with patch("clinic.sms.submit_sms_work"):
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(reverse("accounts:forgot_password"), {"username": user.username}, REMOTE_ADDR="198.51.100.34")
        challenge = SecurityCodeChallenge.objects.get(user=user, purpose=SecurityCodeChallenge.Purpose.PASSWORD_RESET)
        for _ in range(5):
            self.client.post(reverse("accounts:recovery_code"), {"code": "00000000"}, REMOTE_ADDR="198.51.100.34")
        challenge.refresh_from_db()
        self.assertEqual(challenge.failed_attempts, 5)
        self.assertIsNotNone(challenge.invalidated_at)
        self.client.post(reverse("accounts:recovery_code"), {"code": derive_security_code(challenge.pk)}, REMOTE_ADDR="198.51.100.34")
        self.assertFalse(self.client.session.get("password_recovery_verified_challenge"))

    def test_staff_phone_is_not_saved_until_code_verification(self):
        self.client.force_login(self.administrator)
        with patch("clinic.sms.submit_sms_work") as submit:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(reverse("accounts:profile_phone_enroll"), {
                    "phone": "024 777 8899", "current_password": "TestPass-482!",
                }, REMOTE_ADDR="198.51.100.35")
        self.assertRedirects(response, reverse("accounts:profile_phone_verify"))
        self.administrator.refresh_from_db()
        self.assertFalse(self.administrator.phone_verified_at)
        challenge = SecurityCodeChallenge.objects.get(user=self.administrator, purpose=SecurityCodeChallenge.Purpose.PHONE_VERIFICATION)
        queued = SMSOutboxMessage.objects.get(security_challenge=challenge)
        submit.assert_called_once_with(queued.pk)
        code = derive_security_code(challenge.pk)
        response = self.client.post(reverse("accounts:profile_phone_verify"), {"code": code}, REMOTE_ADDR="198.51.100.35")
        self.assertRedirects(response, reverse("accounts:profile"))
        self.administrator.refresh_from_db()
        self.assertEqual(self.administrator.phone, "+233247778899")
        self.assertIsNotNone(self.administrator.phone_verified_at)
        self.assertTrue(AuditLog.objects.filter(action="staff.recovery_phone_verified", actor=self.administrator).exists())

    def test_initial_superuser_phone_setup_is_out_of_band_and_never_trusts_unverified_phone(self):
        root = get_user_model().objects.create_superuser(username="initialroot", email="root@example.com", password="TestPass-482!")
        output = StringIO()
        with patch("clinic.management.commands.setup_superuser_recovery_phone.getpass", side_effect=["0247778899", "0247778899"]), patch("clinic.sms.submit_sms_work") as submit:
            with self.captureOnCommitCallbacks(execute=True):
                call_command("setup_superuser_recovery_phone", "initialroot", stdout=output)
        root.refresh_from_db()
        self.assertFalse(root.phone)
        self.assertIsNone(root.phone_verified_at)
        challenge = SecurityCodeChallenge.objects.get(user=root, purpose=SecurityCodeChallenge.Purpose.PHONE_VERIFICATION)
        self.assertEqual(challenge.phone, "+233247778899")
        queued = SMSOutboxMessage.objects.get(security_challenge=challenge)
        self.assertEqual(queued.message, "")
        self.assertNotIn(derive_security_code(challenge.pk), output.getvalue())
        self.assertNotIn("0247778899", output.getvalue())
        submit.assert_called_once_with(queued.pk)

    def test_state_changing_requests_require_csrf_token(self):
        patient = self.make_patient()
        appointment = self.make_appointment(patient=patient)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.receptionist)
        response = client.post(reverse("appointment:check_in", args=[appointment.pk]))
        self.assertEqual(response.status_code, 403)
