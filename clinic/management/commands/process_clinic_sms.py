from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from django.utils import timezone

from clinic.models import ClinicConfiguration, SMSOutboxMessage
from clinic.sms import _clinic_datetime, enqueue_due_renewals, process_outbox_message, recover_expired_claims
from optical.models import CollectionRecordLine


MAX_BATCH_SIZE = 100


class Command(BaseCommand):
    help = "Enqueue eligible glasses renewals and process a bounded batch of clinic SMS messages."

    def add_arguments(self, parser):
        parser.add_argument("--batch-size", type=int, default=25, help=f"Maximum messages to inspect (1-{MAX_BATCH_SIZE}).")
        parser.add_argument("--dry-run", action="store_true", help="Count eligible work without writing or sending.")

    def handle(self, *args, **options):
        batch_size = options["batch_size"]
        if not 1 <= batch_size <= MAX_BATCH_SIZE:
            raise CommandError(f"--batch-size must be between 1 and {MAX_BATCH_SIZE}.")

        now = timezone.now()
        if options["dry_run"]:
            expired_count = SMSOutboxMessage.objects.filter(
                status=SMSOutboxMessage.Status.SENDING,
                claim_expires_at__lte=now,
            ).order_by("claim_expires_at", "pk").values_list("pk", flat=True)[:batch_size].count()
            remaining = batch_size - expired_count
            due_count = 0
            if remaining:
                due_count = SMSOutboxMessage.objects.filter(
                    status=SMSOutboxMessage.Status.QUEUED,
                ).filter(Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now)).order_by(
                    "created_at", "pk",
                ).values_list("pk", flat=True)[:remaining].count()
            renewal_count = 0
            clinic = ClinicConfiguration.active()
            if clinic:
                local_now = _clinic_datetime(now, clinic)
                if local_now.timetz().replace(tzinfo=None) >= clinic.glasses_renewal_reminder_time:
                    oldest = local_now.date() - timedelta(days=clinic.glasses_renewal_catch_up_days)
                    renewal_count = CollectionRecordLine.objects.active_cycles().filter(
                        renewal_due_date__gte=oldest, renewal_due_date__lte=local_now.date(),
                    ).values("collection_record__patient_id", "renewal_due_date").distinct().count()
            self.stdout.write(
                f"Dry run: {due_count} queued message(s) ready; {expired_count} expired claim(s) need reconciliation; "
                f"{renewal_count} patient/date renewal group(s) fall inside the configured catch-up window; "
                f"renewal sending is {'enabled' if clinic and clinic.glasses_renewal_sms_enabled else 'disabled'}."
            )
            return

        recovered = recover_expired_claims(now=now, max_count=batch_size)
        remaining = batch_size - recovered
        enqueued = enqueue_due_renewals(now=now, limit=remaining) if remaining else 0
        remaining = max(remaining - enqueued, 0)
        ids = list(SMSOutboxMessage.objects.filter(
            status=SMSOutboxMessage.Status.QUEUED,
        ).filter(Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now)).order_by(
            "created_at", "pk",
        ).values_list("pk", flat=True)[:remaining]) if remaining else []

        outcomes = {}
        for message_id in ids:
            result = process_outbox_message(message_id)
            label = str(result or "claimed-elsewhere")
            outcomes[label] = outcomes.get(label, 0) + 1

        summary = ", ".join(f"{name}: {count}" for name, count in sorted(outcomes.items())) or "no queued work"
        self.stdout.write(
            f"Enqueued {enqueued} renewal event(s); processed {sum(outcomes.values())} message(s); "
            f"marked {recovered} expired claim(s) uncertain; {summary}."
        )
