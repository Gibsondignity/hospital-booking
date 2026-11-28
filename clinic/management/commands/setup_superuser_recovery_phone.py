from getpass import getpass

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from clinic.models import SecurityCodeChallenge
from clinic.services import log_event, normalise_ghana_phone, valid_ghana_phone
from clinic.sms import enqueue_security_code


class Command(BaseCommand):
    help = "Queue a verified recovery-phone setup code for a superuser through the clinic SMS outbox."

    def add_arguments(self, parser):
        parser.add_argument("username", help="Username of the initial superuser account.")

    def handle(self, *args, **options):
        user = get_user_model().objects.filter(username=options["username"], is_superuser=True).first()
        if not user:
            raise CommandError("An existing superuser account is required.")
        if not user.is_active:
            raise CommandError("The superuser account must be active.")
        if user.phone_verified_at:
            raise CommandError("This account already has a verified recovery phone.")

        phone = normalise_ghana_phone(getpass("Enter the recovery phone number (input hidden): "))
        if not valid_ghana_phone(phone):
            raise CommandError("Enter a valid Ghana mobile number.")
        confirmation = normalise_ghana_phone(getpass("Re-enter the recovery phone number: "))
        if confirmation != phone:
            raise CommandError("The phone numbers did not match.")

        with transaction.atomic():
            challenge = enqueue_security_code(
                user=user,
                purpose=SecurityCodeChallenge.Purpose.PHONE_VERIFICATION,
                phone=phone,
            )
            log_event(actor=None, action="staff.initial_superuser_phone_verification_requested", resource=user, metadata={"purpose": "out_of_band_setup"})
        self.stdout.write(self.style.SUCCESS(
            "A verification SMS is queued. Sign in as this superuser, open My profile, and enter the code. "
            "The periodic clinic SMS worker must be running."
        ))
