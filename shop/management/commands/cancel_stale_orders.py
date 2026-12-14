"""Cancel unpaid, unstarted orders older than a threshold.

Examples:
    python manage.py cancel_stale_orders --dry-run
    python manage.py cancel_stale_orders --minutes 15

Orders with any payment attempt are never cancelled automatically.
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from shop.tasks import cancel_stale_pending_orders


class Command(BaseCommand):
    help = "Release stock reserved by stale pending orders that have no payment attempt."

    def add_arguments(self, parser):
        parser.add_argument(
            "--minutes", type=int, default=None,
            help="Age threshold in minutes (defaults to SHOP_ORDERS_AUTOCANCEL_MINUTES).",
        )
        parser.add_argument("--dry-run", action="store_true", help="Report candidates without cancelling")

    def handle(self, *args, **options):
        minutes = options["minutes"]
        if minutes is None:
            minutes = settings.SHOP_ORDERS_AUTOCANCEL_MINUTES
        if minutes <= 0:
            raise CommandError("--minutes must be a positive integer")
        result = cancel_stale_pending_orders(minutes=minutes, dry_run=options["dry_run"])
        if result["dry_run"]:
            self.stdout.write(
                self.style.WARNING(
                    f"dry run: {result['examined']} stale unpaid order(s) would be cancelled"
                )
            )
            return
        self.stdout.write(
            self.style.SUCCESS(
                f"examined {result['examined']}; cancelled {result['cancelled']}; "
                f"skipped due to concurrent state change {result['conflicted']}"
            )
        )
