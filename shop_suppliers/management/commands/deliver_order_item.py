"""Staff command: record what the supplier delivered for a paid order item.

    python manage.py deliver_order_item --item <uuid> --code "ABC-123"
    python manage.py deliver_order_item --item <uuid> --code "user: x" --code "pass: y"

Paste the code or invite exactly as the supplier issued it. The command refuses
an item whose order is not confirmed paid by the payment ledger, so it cannot be
used to hand out goods for an unpaid order.
"""

from django.core.management.base import BaseCommand, CommandError

from shop.models import OrderItem
from shop_suppliers import delivery
from shop_suppliers.models import Fulfillment


class Command(BaseCommand):
    help = "Record the delivered codes for a paid order item and mark it delivered."

    def add_arguments(self, parser):
        parser.add_argument("--item", required=True, help="OrderItem UUID")
        parser.add_argument(
            "--code",
            action="append",
            required=True,
            dest="codes",
            help="One delivered entry; repeat for multiple lines",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Check everything but store nothing",
        )

    def handle(self, *args, **options):
        item_id = options["item"]
        try:
            item = OrderItem.objects.select_related("order").get(pk=item_id)
        except (OrderItem.DoesNotExist, ValueError, Exception):
            raise CommandError(f"No order item with id {item_id}") from None

        self.stdout.write(f"order      : {item.order_id}")
        self.stdout.write(f"item       : {item.pk}  {item.product_name} x{item.quantity}")
        self.stdout.write(f"order state: {item.order.status}")

        if options["dry_run"]:
            self.stdout.write(self.style.WARNING("dry run: nothing stored"))
            return

        try:
            fulfillment = delivery.record_delivery(
                item, options["codes"], actor=None
            )
        except delivery.NotPaid as exc:
            raise CommandError(f"refused: {exc}") from None
        except delivery.DeliveryError as exc:
            raise CommandError(f"refused: {exc}") from None

        item.order.refresh_from_db()
        self.stdout.write(
            self.style.SUCCESS(
                f"delivered: fulfillment {fulfillment.pk} ({fulfillment.status}); "
                f"order is now '{item.order.status}'"
            )
        )
        remaining = (
            item.order.items.count()
            - Fulfillment.objects.filter(
                order_item__order=item.order, status=Fulfillment.Status.DELIVERED
            ).count()
        )
        if remaining:
            self.stdout.write(f"items still to deliver on this order: {remaining}")
