from decimal import Decimal

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, override_settings
from django.urls import reverse

from shop.models import (
    MAX_AMOUNT,
    MAX_STOCK,
    Category,
    InventoryMovement,
    Order,
    OrderIdempotency,
    Product,
)
from shop.services import adjust_stock


class ModelConstraintTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(username="buyer-model")
        cls.category = Category.objects.create(name="Digital", slug="digital")

    def make_product(self, **kwargs):
        fields = {
            "category": self.category,
            "name": "Digital",
            "slug": "digital",
            "kind": "license",
            "price": Decimal("12.34"),
            "currency": "USD",
        }
        fields.update(kwargs)
        return Product(**fields)

    def test_money_model_validation(self):
        valid = [("USD", Decimal("12.34")), ("IRT", Decimal("12000.00")), ("USD", Decimal("0"))]
        for currency, amount in valid:
            with self.subTest(currency=currency, amount=amount):
                self.make_product(currency=currency, price=amount).full_clean()
        for currency, amount in [
            ("IRT", Decimal("1.01")),
            ("USD", Decimal("-0.01")),
            ("USD", Decimal("0.001")),
            ("USD", MAX_AMOUNT + 1),
        ]:
            with self.subTest(currency=currency, amount=amount), self.assertRaises(ValidationError):
                self.make_product(currency=currency, price=amount).full_clean()

    def test_money_and_currency_database_constraints(self):
        for currency, amount in [
            ("IRT", Decimal("1.01")),
            ("USD", Decimal("-0.01")),
            ("EUR", Decimal("10.00")),
        ]:
            with (
                self.subTest(currency=currency, amount=amount),
                self.assertRaises(IntegrityError),
                transaction.atomic(),
            ):
                self.make_product(currency=currency, price=amount).save()
            with (
                self.subTest(order_currency=currency, amount=amount),
                self.assertRaises(IntegrityError),
                transaction.atomic(),
            ):
                Order.objects.create(user=self.user, currency=currency, total_amount=amount)

    def test_stock_and_valid_choices_database_constraints(self):
        for field, value in [
            ("stock_quantity", -1),
            ("committed_quantity", -1),
            ("kind", "physical"),
            ("provider", "unverified"),
        ]:
            with self.subTest(field=field), self.assertRaises(IntegrityError), transaction.atomic():
                self.make_product(**{field: value}).save()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make_product(stock_quantity=MAX_STOCK, committed_quantity=1).save()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Order.objects.create(
                user=self.user, status="unknown", total_amount=Decimal("1.00"), currency="USD"
            )

    def test_database_enforces_idempotency_user_and_key(self):
        order = Order.objects.create(user=self.user, total_amount=Decimal("1.00"), currency="USD")
        OrderIdempotency.objects.create(
            user=self.user, key_digest="a" * 64, request_digest="b" * 64, order=order
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            OrderIdempotency.objects.create(
                user=self.user, key_digest="a" * 64, request_digest="b" * 64
            )

    def test_admin_saving_stale_product_preserves_inventory(self):
        from shop.admin import ProductAdmin

        product = self.make_product(stock_quantity=10)
        product.save()
        stale = Product.objects.get(pk=product.pk)
        Product.objects.filter(pk=product.pk).update(stock_quantity=8, committed_quantity=2)
        stale.name = "Updated catalog title"
        ProductAdmin(Product, admin.site).save_model(None, stale, None, change=True)
        product.refresh_from_db()
        self.assertEqual((product.stock_quantity, product.committed_quantity), (8, 2))
        self.assertEqual(product.name, "Updated catalog title")

    def test_staff_adjustment_is_audited_and_guards_capacity(self):
        product = self.make_product(stock_quantity=3, committed_quantity=2)
        product.save()
        adjust_stock(product=product, delta=5, actor=self.user, note="New supply")
        adjust_stock(product=product, delta=-2, actor=self.user, note="Correction")
        product.refresh_from_db()
        self.assertEqual((product.stock_quantity, product.committed_quantity), (6, 2))
        self.assertEqual(
            list(InventoryMovement.objects.order_by("created_at").values_list("delta", flat=True)),
            [5, -2],
        )
        for delta, reason in [(0, "reason"), (-7, "reason"), (1, " "), (MAX_STOCK, "reason")]:
            with self.subTest(delta=delta), self.assertRaises(ValidationError):
                adjust_stock(product=product, delta=delta, actor=self.user, note=reason)
        product.refresh_from_db()
        self.assertEqual(product.stock_quantity, 6)
        self.assertEqual(InventoryMovement.objects.count(), 2)

    def test_initial_migration_applied(self):
        executor = MigrationExecutor(connection)
        self.assertIn(("shop", "0001_initial"), executor.loader.applied_migrations)
        with connection.cursor() as cursor:
            self.assertIn("shop_order", connection.introspection.table_names(cursor))
            self.assertIn("shop_product", connection.introspection.table_names(cursor))


@override_settings(ROOT_URLCONF="shop.tests.urls", ALLOWED_HOSTS=["testserver"])
class ShopAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.staff = User.objects.create_superuser(username="shop-admin", password="strong-password")
        cls.regular = User.objects.create_user(
            username="regular-admin", password="strong-password", is_staff=True
        )
        cls.category = Category.objects.create(name="Digital", slug="digital")
        cls.product = Product.objects.create(
            category=cls.category,
            name="License",
            slug="license",
            kind="license",
            price=Decimal("5.00"),
            currency="USD",
            stock_quantity=3,
        )

    def test_superuser_adjustment_requires_reason_and_records_actor(self):
        self.client.force_login(self.staff)
        url = reverse("admin:shop_product_adjust_stock", args=[self.product.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.post(url, {"delta": 5, "note": ""}).status_code, 200)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, 3)
        response = self.client.post(url, {"delta": 5, "note": "Restock"})
        self.assertEqual(response.status_code, 302)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, 8)
        movement = InventoryMovement.objects.get()
        self.assertEqual(
            (movement.actor, movement.delta, movement.note, movement.kind),
            (self.staff, 5, "Restock", "adjustment"),
        )

    def test_stock_form_requires_change_permission(self):
        self.client.force_login(self.regular)
        url = reverse("admin:shop_product_adjust_stock", args=[self.product.pk])
        self.assertEqual(self.client.post(url, {"delta": 10, "note": "no"}).status_code, 403)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, 3)
        self.assertFalse(InventoryMovement.objects.exists())

    def test_admin_cannot_edit_or_delete_order(self):
        self.client.force_login(self.staff)
        order = Order.objects.create(user=self.staff, total_amount=Decimal("5.00"), currency="USD")
        change = reverse("admin:shop_order_change", args=[order.pk])
        response = self.client.get(change)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.post(change, {"status": "paid"}).status_code, 403)
        self.assertEqual(
            self.client.post(
                reverse("admin:shop_order_delete", args=[order.pk]), {"post": "yes"}
            ).status_code,
            403,
        )
        order.refresh_from_db()
        self.assertEqual(order.status, "pending")
