from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from django.utils import timezone

from clinic.models import SMSOutboxMessage
from clinic.sms import process_outbox_message, recover_expired_claims


MAX_BATCH_SIZE = 100


class Command(BaseCommand):
    help = "Process a bounded batch of queued clinic SMS messages."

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
            self.stdout.write(f"Dry run: {due_count} queued message(s) ready; {expired_count} expired claim(s) need reconciliation.")
            return

        recovered = recover_expired_claims(now=now, max_count=batch_size)
        remaining = batch_size - recovered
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
        self.stdout.write(f"Processed {sum(outcomes.values())} message(s); marked {recovered} expired claim(s) uncertain; {summary}.")
