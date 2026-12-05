import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connections
from django.test import TransactionTestCase
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from shop.models import Category, InventoryMovement, Order, OrderIdempotency, Product
from shop.services import Conflict, cancel_order, create_order


class ConcurrencyTests(TransactionTestCase):
    """Use separate connections and real commits, not TestCase's outer transaction."""

    def tearDown(self):
        # Worker threads closed their own connections; make sure the next test
        # class gets a fresh, live connection on every backend.
        connections.close_all()
        super().tearDown()

    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username="concurrent-buyer")
        self.other = User.objects.create_user(username="concurrent-other")
        category = Category.objects.create(name="Digital", slug="digital")
        self.product = Product.objects.create(
            category=category,
            name="License",
            slug="license",
            kind="license",
            currency="USD",
            price=Decimal("1.00"),
            stock_quantity=1,
        )

    def run_threads(self, worker, *jobs):
        barrier = Barrier(len(jobs))

        def run(job):
            # Worker threads get their own connection; always close it so the
            # test process' main connection is the only one left afterwards.
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return worker(*job)
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=len(jobs)) as executor:
            results = list(executor.map(run, jobs))
        # Worker threads may have closed the shared test connection wrapper;
        # reset it in the main thread so the next test starts cleanly.
        connections.close_all()
        return results

    def test_database_failure_rolls_back_order_and_stock(self):
        from django.db import IntegrityError

        # An unsaved product with a random primary key violates the FK on INSERT,
        # deterministically on both SQLite (foreign_keys=ON) and PostgreSQL.
        missing_product = Product(pk=uuid.uuid4())
        real_create = InventoryMovement.objects.create

        def create_invalid_movement(**kwargs):
            kwargs["product"] = missing_product
            return real_create(**kwargs)

        with patch(
            "shop.services.InventoryMovement.objects.create", side_effect=create_invalid_movement
        ):
            with self.assertRaises(IntegrityError):
                create_order(
                    user=self.user,
                    key="commit-fault",
                    items=[{"product": self.product.pk, "quantity": 1}],
                )
        self.product.refresh_from_db()
        self.assertEqual((self.product.stock_quantity, self.product.committed_quantity), (1, 0))
        self.assertFalse(Order.objects.exists())
        self.assertFalse(OrderIdempotency.objects.exists())
        self.assertFalse(InventoryMovement.objects.exists())

    def test_simultaneous_last_unit_never_oversells(self):
        def buy(user_id, key):
            user = get_user_model().objects.get(pk=user_id)
            try:
                order, created = create_order(
                    user=user, key=key, items=[{"product": self.product.pk, "quantity": 1}]
                )
                return "created", order.pk, created
            except ValidationError:
                return "sold-out", None, None

        outcomes = self.run_threads(buy, (self.user.pk, "one"), (self.other.pk, "two"))
        self.assertEqual(sorted(result[0] for result in outcomes), ["created", "sold-out"])
        self.product.refresh_from_db()
        self.assertEqual((self.product.stock_quantity, self.product.committed_quantity), (0, 1))
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(OrderIdempotency.objects.count(), 1)

    def test_simultaneous_same_key_returns_one_order(self):
        def buy(user_id, key):
            user = get_user_model().objects.get(pk=user_id)
            order, created = create_order(
                user=user, key=key, items=[{"product": self.product.pk, "quantity": 1}]
            )
            return order.pk, created

        outcomes = self.run_threads(buy, (self.user.pk, "same"), (self.user.pk, "same"))
        self.assertEqual(outcomes[0][0], outcomes[1][0])
        self.assertEqual(sorted(result[1] for result in outcomes), [False, True])
        self.product.refresh_from_db()
        self.assertEqual((self.product.stock_quantity, self.product.committed_quantity), (0, 1))
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(InventoryMovement.objects.filter(kind="reservation").count(), 1)

    def test_simultaneous_cancellation_restores_only_once(self):
        order, _ = create_order(
            user=self.user, key="initial", items=[{"product": self.product.pk, "quantity": 1}]
        )

        def cancel(_):
            try:
                cancel_order(order=order, user=self.user)
                return "cancelled"
            except Conflict:
                return "conflict"

        self.assertEqual(sorted(self.run_threads(cancel, (1,), (2,))), ["cancelled", "conflict"])
        order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(order.status, "cancelled")
        self.assertEqual((self.product.stock_quantity, self.product.committed_quantity), (1, 0))
        self.assertEqual(InventoryMovement.objects.filter(kind="cancellation").count(), 1)

    def test_cancel_races_payment_claim_without_restoring_after_claim(self):
        order, _ = create_order(
            user=self.user, key="initial", items=[{"product": self.product.pk, "quantity": 1}]
        )

        def race(operation):
            # SQLite shared-cache test databases may return SQLITE_LOCKED on a
            # simultaneous writer. Retry after the competing transaction commits.
            import sqlite3
            import time

            from django.db import OperationalError

            busy = getattr(sqlite3, "SQLITE_BUSY", 5) & 0xFF
            locked = getattr(sqlite3, "SQLITE_LOCKED", 6) & 0xFF
            for attempt in range(10):
                try:
                    if operation == "pay":
                        return operation, Order.objects.filter(
                            pk=order.pk, status="pending"
                        ).update(status="payment_pending", updated_at=timezone.now())
                    try:
                        cancel_order(order=Order.objects.get(pk=order.pk), user=self.user)
                        return operation, 1
                    except Conflict:
                        return operation, 0
                except OperationalError as error:
                    code = getattr(error.__cause__, "sqlite_errorcode", 0) or 0
                    if (code & 0xFF) not in (busy, locked) or attempt == 9:
                        raise
                    time.sleep(0.02 * (2**attempt))

        outcomes = dict(self.run_threads(race, ("pay",), ("cancel",)))
        self.assertEqual(outcomes["pay"] + outcomes["cancel"], 1)
        self.product.refresh_from_db()
        order.refresh_from_db()
        if outcomes["pay"]:
            self.assertEqual(order.status, "payment_pending")
            self.assertEqual((self.product.stock_quantity, self.product.committed_quantity), (0, 1))
        else:
            self.assertEqual(order.status, "cancelled")
            self.assertEqual((self.product.stock_quantity, self.product.committed_quantity), (1, 0))
