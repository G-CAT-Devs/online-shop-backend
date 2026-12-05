import sys
import uuid
from decimal import Decimal
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.db import IntegrityError, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.views.debug import ExceptionReporter
from rest_framework.test import APIClient

from shop.models import Category, Order, OrderItem, Product
from shop_suppliers.crypto import DeliveryCryptoError, decrypt_delivery, encrypt_delivery
from shop_suppliers.models import CatalogSyncLock, EncryptedDelivery, Fulfillment, SupplierProduct
from shop_suppliers.services import fulfill_order_item, sync_catalog


@override_settings(ROOT_URLCONF="shop_suppliers.urls")
class SupplierSecurityTests(TestCase):
    def setUp(self):
        self.key = Fernet.generate_key()
        user_model = get_user_model()
        self.owner = user_model.objects.create_user(username="owner")
        self.other = user_model.objects.create_user(username="other")
        self.staff = user_model.objects.create_user(
            username="staff", is_staff=True, is_superuser=True
        )
        category = Category.objects.create(name="category", slug="category")
        self.product = Product.objects.create(
            category=category,
            name="p",
            slug="p",
            kind="license",
            price=Decimal("4.00"),
            currency="USD",
            provider="aix",
            external_sku="sku-a",
            stock_quantity=7,
        )
        self.order = Order.objects.create(
            user=self.owner, status="paid", currency="USD", total_amount="4.00"
        )
        self.item = OrderItem.objects.create(
            order=self.order,
            product=self.product,
            product_name="p",
            quantity=1,
            unit_price="4.00",
            total_price="4.00",
            provider="aix",
            external_sku="sku-a",
        )
        self.fulfillment = Fulfillment.objects.create(order_item=self.item, status="delivered")
        self.client = APIClient()
        self.url = f"/items/{self.item.pk}/delivery/"
        self.delivery_value = "localized-" + uuid.uuid4().hex

    def _create_delivery(self):
        ciphertext = encrypt_delivery([self.delivery_value])
        return EncryptedDelivery.objects.create(fulfillment=self.fulfillment, ciphertext=ciphertext)

    def test_delivery_ciphertext_is_separate_and_encrypted(self):
        with override_settings(SHOP_SUPPLIERS_FERNET_KEY=self.key):
            row = self._create_delivery()
            self.assertNotIn(self.delivery_value.encode(), bytes(row.ciphertext))
            self.assertEqual(decrypt_delivery(row.ciphertext), [self.delivery_value])
            self.assertNotIn(self.delivery_value, repr(self.fulfillment.__dict__))
            self.assertNotIn(self.delivery_value, repr(row.__dict__))

    def test_crypto_rejects_missing_invalid_or_wrong_key_and_invalid_input(self):
        with override_settings(SHOP_SUPPLIERS_FERNET_KEY=None):
            with self.assertRaises(ImproperlyConfigured):
                encrypt_delivery([self.delivery_value])
        with override_settings(SHOP_SUPPLIERS_FERNET_KEY="invalid"):
            with self.assertRaises(ImproperlyConfigured):
                encrypt_delivery([self.delivery_value])
        with override_settings(SHOP_SUPPLIERS_FERNET_KEY=self.key):
            with self.assertRaises(DeliveryCryptoError):
                encrypt_delivery([])
            ciphertext = encrypt_delivery([self.delivery_value])
        with override_settings(SHOP_SUPPLIERS_FERNET_KEY=Fernet.generate_key()):
            with self.assertRaises(DeliveryCryptoError):
                decrypt_delivery(ciphertext)

    def test_crypto_traceback_does_not_expose_input_or_key_when_debug_off(self):
        plaintext = "delivery-" + uuid.uuid4().hex
        invalid_key = "not-fernet-" + uuid.uuid4().hex
        # Place fixtures in the test caller frame, which callers are responsible
        # for redacting. Test the decorated helper's own traceback frames.
        for key, items in [(invalid_key, [plaintext]), (self.key, [plaintext, ""])]:
            with override_settings(DEBUG=False, SHOP_SUPPLIERS_FERNET_KEY=key):
                try:
                    encrypt_delivery(items)
                except (DeliveryCryptoError, ImproperlyConfigured):
                    exc_type, exc_value, tb = sys.exc_info()
                    html = ExceptionReporter(
                        None, exc_type, exc_value, tb.tb_next, is_email=True
                    ).get_traceback_html()
                    self.assertNotIn(plaintext, html)
                    self.assertNotIn(invalid_key, html)
                else:
                    self.fail("Expected a sanitized cryptography exception")

    def test_delivery_is_unconditionally_disabled_for_owner_staff_and_other(self):
        with override_settings(SHOP_SUPPLIERS_FERNET_KEY=self.key):
            self._create_delivery()
            for user in [self.owner, self.other, self.staff]:
                self.client.force_authenticate(user)
                for order_status in [
                    "pending",
                    "payment_pending",
                    "paid",
                    "fulfilled",
                    "cancelled",
                ]:
                    self.order.status = order_status
                    self.order.save(update_fields=["status"])
                    response = self.client.get(self.url)
                    self.assertEqual(response.status_code, 404)
                    self.assertNotContains(response, self.delivery_value, status_code=404)
                self.assertEqual(
                    self.client.post(self.url, {"status": "delivered"}).status_code, 405
                )

    def test_anonymous_and_missing_key_fail_closed(self):
        with override_settings(SHOP_SUPPLIERS_FERNET_KEY=self.key):
            self._create_delivery()
        self.assertIn(self.client.get(self.url).status_code, (401, 403))
        self.client.force_authenticate(self.owner)
        with override_settings(SHOP_SUPPLIERS_FERNET_KEY=None):
            self.assertEqual(self.client.get(self.url).status_code, 404)
        with override_settings(SHOP_SUPPLIERS_FERNET_KEY=Fernet.generate_key()):
            self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_fulfillment_unique_and_request_uuid_stable(self):
        request_id = self.fulfillment.request_id
        self.fulfillment.refresh_from_db()
        self.assertEqual(self.fulfillment.request_id, request_id)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Fulfillment.objects.create(order_item=self.item)
        self.assertEqual(Fulfillment.objects.filter(order_item=self.item).count(), 1)

    def test_purchase_guard_is_unconditionally_disabled(self):
        with patch("urllib3.PoolManager") as transport:
            for order_status in ["pending", "payment_pending", "paid", "fulfilled", "cancelled"]:
                self.order.status = order_status
                self.order.save(update_fields=["status"])
                with override_settings(
                    SHOP_SUPPLIERS_ORDERS_ENABLED=True, SHOP_SUPPLIERS_AKUNDING_RISK_APPROVED=True
                ):
                    with self.assertRaises(NotImplementedError):
                        fulfill_order_item(self.item.pk, max_total="1.00")
            transport.assert_not_called()

    def test_catalog_sync_does_not_run_on_sqlite(self):
        # SQLite SELECT FOR UPDATE is a no-op; fail instead of racing snapshots.
        with patch("shop_suppliers.services.AixClient") as client:
            with self.assertRaises(ImproperlyConfigured):
                sync_catalog("aix")
            client.assert_not_called()
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, 7)
        self.assertEqual(SupplierProduct.objects.count(), 0)

    def test_catalog_sync_sqlite_requires_explicit_opt_in(self):
        # Even with the dev opt-in, a real client must be used; no shop stock changes.
        with patch("shop_suppliers.services.CLIENTS", {"aix": _FakeCatalog([])}):
            with self.assertRaises(ImproperlyConfigured):
                sync_catalog("aix")

    def test_sync_rejects_enclosing_database_transaction_before_network(self):
        # TestCase already provides an outer transaction.
        with (
            patch("shop_suppliers.services._supports_sync_locks", return_value=True),
            patch("shop_suppliers.services.CLIENTS", {"aix": lambda: _FakeCatalog([])}),
            patch.object(_FakeCatalog, "list_products") as network,
        ):
            with self.assertRaises(ImproperlyConfigured):
                sync_catalog("aix")
            network.assert_not_called()

class SupplierSyncTests(TransactionTestCase):
    """sync_catalog refuses to run inside a transaction, so no TestCase wrapper."""

    def setUp(self):
        category = Category.objects.create(name="category", slug="category")
        self.product = Product.objects.create(
            category=category,
            name="p",
            slug="p",
            kind="license",
            price=Decimal("4.00"),
            currency="USD",
            provider="aix",
            external_sku="sku-a",
            stock_quantity=7,
        )
        self.product.committed_quantity = 3
        Product.objects.filter(pk=self.product.pk).update(committed_quantity=3)

    def test_sync_uses_separate_table_and_never_touches_reserved_stock(self):
        record = {
            "external_sku": "sku-a",
            "name": "external",
            "supplier_price": Decimal("1.10"),
            "currency": "USDT",
            "supplier_stock": 44,
            "available": True,
        }
        stale = SupplierProduct.objects.create(
            provider="aix",
            external_sku="stale",
            name="stale",
            supplier_price=1,
            supplier_stock=10,
            available=True,
            last_seen_sync=uuid.uuid4(),
        )

        # Verify the ORM transformation; real row-lock concurrency requires PostgreSQL.
        def get_unlocked_sync_row(provider):
            return CatalogSyncLock.objects.get_or_create(provider=provider)[0]

        with (
            patch("shop_suppliers.services._supports_sync_locks", return_value=True),
            patch("shop_suppliers.services._get_sync_lock", side_effect=get_unlocked_sync_row),
            patch("shop_suppliers.services.CLIENTS", {"aix": lambda: _FakeCatalog([record])}),
        ):
            self.assertEqual(sync_catalog("aix"), 1)
        self.product.refresh_from_db()
        stale.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, 7)
        self.assertEqual(self.product.committed_quantity, 3)
        self.assertFalse(stale.available)
        snapshot = SupplierProduct.objects.get(provider="aix", external_sku="sku-a")
        self.assertEqual(snapshot.supplier_stock, 44)
        self.assertEqual(snapshot.supplier_price, Decimal("1.1"))
        self.assertEqual(snapshot.currency, "USDT")


class _FakeCatalog:
    def __init__(self, products):
        self.products = products

    def list_products(self):
        return self.products
