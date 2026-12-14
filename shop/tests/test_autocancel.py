"""Stale unpaid-order cancellation: never cancel a payment that may be in flight."""

from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from shop.models import Category, InventoryMovement, Order, OrderIdempotency, Product
from shop.services import Conflict
from shop.tasks import cancel_stale_pending_orders, cancel_stale_pending_orders_task
from shop_payments.models import Payment


@override_settings(USE_SQLITE=True, ALLOWED_HOSTS=["testserver"])
class CancelStaleOrdersTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="autocancel-buyer")
        self.category = Category.objects.create(name="Digital", slug="digital")
        self.product = Product.objects.create(
            category=self.category,
            name="Test subscription",
            slug="autocancel-product",
            kind=Product.Kind.SUBSCRIPTION,
            price=Decimal("10.00"),
            currency="USD",
            stock_quantity=5,
        )

    def make_order(self, *, status=Order.Status.PENDING, age_minutes=30, with_item=True):
        order = Order.objects.create(
            user=self.user,
            total_amount=Decimal("10.00"),
            currency="USD",
            status=status,
        )
        Order.objects.filter(pk=order.pk).update(
            created_at=timezone.now() - timedelta(minutes=age_minutes)
        )
        order.refresh_from_db()
        if with_item:
            Product.objects.filter(pk=self.product.pk).update(
                stock_quantity=4,
                committed_quantity=1,
            )
            from shop.models import OrderItem

            OrderItem.objects.create(
                order=order,
                product=self.product,
                product_name=self.product.name,
                quantity=1,
                unit_price=Decimal("10.00"),
                total_price=Decimal("10.00"),
                provider=Product.Provider.INTERNAL,
                external_sku="",
            )
        return order

    def payment_for(self, order):
        return Payment.objects.create(
            order=order,
            provider=Payment.Provider.ZARINPAL,
            status=Payment.Status.PENDING,
            amount=order.total_amount,
            currency=order.currency,
        )

    def test_old_pending_order_is_cancelled_and_stock_restored(self):
        order = self.make_order(age_minutes=16)

        result = cancel_stale_pending_orders(minutes=15)

        order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(result, {"examined": 1, "cancelled": 1, "conflicted": 0, "dry_run": False})
        self.assertEqual(order.status, Order.Status.CANCELLED)
        self.assertEqual((self.product.stock_quantity, self.product.committed_quantity), (5, 0))
        movement = InventoryMovement.objects.get(order=order)
        self.assertEqual(movement.kind, InventoryMovement.Kind.CANCELLATION)
        self.assertEqual(movement.delta, 1)

    def test_new_pending_order_is_untouched(self):
        order = self.make_order(age_minutes=14)

        result = cancel_stale_pending_orders(minutes=15)

        order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(result["cancelled"], 0)
        self.assertEqual(order.status, Order.Status.PENDING)
        self.assertEqual((self.product.stock_quantity, self.product.committed_quantity), (4, 1))

    def test_old_payment_pending_order_is_never_cancelled(self):
        order = self.make_order(status=Order.Status.PAYMENT_PENDING, age_minutes=30)

        result = cancel_stale_pending_orders(minutes=15)

        order.refresh_from_db()
        self.assertEqual(result["cancelled"], 0)
        self.assertEqual(order.status, Order.Status.PAYMENT_PENDING)

    def test_pending_order_with_any_payment_row_is_never_cancelled(self):
        order = self.make_order(age_minutes=30)
        self.payment_for(order)

        result = cancel_stale_pending_orders(minutes=15)

        order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(result["cancelled"], 0)
        self.assertEqual(order.status, Order.Status.PENDING)
        self.assertEqual((self.product.stock_quantity, self.product.committed_quantity), (4, 1))

    def test_topup_order_with_no_items_is_cancelled_too(self):
        order = self.make_order(age_minutes=30, with_item=False)
        OrderIdempotency.objects.create(
            user=self.user,
            key_digest=uuid4().hex,
            request_digest=uuid4().hex * 2,
            order=order,
        )

        result = cancel_stale_pending_orders(minutes=15)

        order.refresh_from_db()
        self.assertEqual(result["cancelled"], 1)
        self.assertEqual(order.status, Order.Status.CANCELLED)

    def test_second_run_is_idempotent(self):
        self.make_order(age_minutes=30)

        first = cancel_stale_pending_orders(minutes=15)
        second = cancel_stale_pending_orders(minutes=15)

        self.assertEqual(first["cancelled"], 1)
        self.assertEqual(second["examined"], 0)
        self.assertEqual(second["cancelled"], 0)
        self.assertEqual(InventoryMovement.objects.filter(kind=InventoryMovement.Kind.CANCELLATION).count(), 1)

    def test_expected_conflict_from_concurrent_state_change_is_counted_and_continues(self):
        first = self.make_order(age_minutes=30)
        second = self.make_order(age_minutes=30)
        with patch("shop.tasks.cancel_order", side_effect=[Conflict("already changed"), None]):
            result = cancel_stale_pending_orders(minutes=15)
        self.assertEqual(result["examined"], 2)
        self.assertEqual(result["conflicted"], 1)
        self.assertEqual(result["cancelled"], 1)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.status, Order.Status.PENDING)
        self.assertEqual(second.status, Order.Status.PENDING)

    def test_dry_run_command_changes_nothing(self):
        order = self.make_order(age_minutes=30)
        output = StringIO()

        call_command("cancel_stale_orders", "--minutes", "15", "--dry-run", stdout=output)

        order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertIn("dry run: 1", output.getvalue())
        self.assertEqual(order.status, Order.Status.PENDING)
        self.assertEqual((self.product.stock_quantity, self.product.committed_quantity), (4, 1))
        self.assertFalse(InventoryMovement.objects.exists())

    @override_settings(SHOP_ORDERS_AUTOCANCEL_MINUTES=15)
    def test_celery_task_uses_configured_threshold(self):
        order = self.make_order(age_minutes=16)
        result = cancel_stale_pending_orders_task()
        order.refresh_from_db()
        self.assertEqual(result["cancelled"], 1)
        self.assertEqual(order.status, Order.Status.CANCELLED)

    def test_beat_schedule_points_to_the_registered_task_name(self):
        from django.conf import settings

        entry = settings.CELERY_BEAT_SCHEDULE["shop-cancel-stale-pending-orders"]
        self.assertEqual(entry["task"], cancel_stale_pending_orders_task.name)


class CancelStaleCommandValidationTests(TestCase):
    def test_non_positive_minutes_is_a_management_error(self):
        from django.core.management.base import CommandError

        with self.assertRaises(CommandError):
            call_command("cancel_stale_orders", "--minutes", "0")
