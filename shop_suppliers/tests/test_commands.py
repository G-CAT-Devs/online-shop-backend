"""The catalog import command uses only mocked catalog clients."""

import uuid
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TransactionTestCase, override_settings

from shop.models import Product
from shop_suppliers.clients import SupplierConfigurationError
from shop_suppliers.models import CatalogSyncLock, SupplierProduct

RECORD = {
    "external_sku": "sku-1",
    "name": "AI Account",
    "description": "One month subscription\nInstant delivery",
    "supplier_price": Decimal("8.00"),
    "currency": "USDT",
    "supplier_stock": 10,
    "available": True,
}


class _FakeCatalog:
    def list_products(self):
        return [RECORD]


class _EmptyCatalog:
    def list_products(self):
        return []


class SyncSuppliersCommandTests(TransactionTestCase):
    """sync_catalog requires row locks (PostgreSQL); SQLite-only pieces are patched."""

    def run_command(self, *args):
        out = StringIO()
        call_command("sync_suppliers", *args, stdout=out)
        return out.getvalue()

    def seed_snapshot(self):
        """The import reads the snapshot table; the fetch is a separate step."""
        SupplierProduct.objects.create(
            provider="aix",
            external_sku=RECORD["external_sku"],
            last_seen_sync=uuid.uuid4(),
            **{k: RECORD[k] for k in ("name", "description", "supplier_price", "available")},
            supplier_stock=RECORD["supplier_stock"],
        )

    def sync_patches(self, client):
        def lock_row(provider):
            return CatalogSyncLock.objects.get_or_create(provider=provider)[0]

        return (
            patch("shop_suppliers.services._supports_sync_locks", return_value=True),
            patch("shop_suppliers.services._get_sync_lock", side_effect=lock_row),
            patch("shop_suppliers.services.CLIENTS", {"aix": client}),
            patch("shop_suppliers.management.commands.sync_suppliers.CLIENTS", {"aix": client}),
        )

    @override_settings(
        SHOP_SUPPLIERS_IMPORT_MARGIN_PERCENT=25, SHOP_SUPPLIERS_IMPORT_REQUIRE_REVIEW=True
    )
    def test_import_creates_inactive_product_with_margin(self):
        self.seed_snapshot()
        output = self.run_command("--provider", "aix")
        product = Product.objects.get(slug="aix-sku-1")
        # 8.00 USDT + 25% = 10.00 USD
        self.assertEqual(product.price, Decimal("10.00"))
        self.assertEqual(product.currency, "USD")
        self.assertEqual(product.provider, "aix")
        self.assertEqual(product.external_sku, "sku-1")
        self.assertFalse(product.is_active)
        self.assertEqual(product.stock_quantity, 0)  # supplier stock is advisory
        self.assertEqual(product.description, "One month subscription\nInstant delivery")
        self.assertIn("Imported 1 new", output)

    @override_settings(
        SHOP_SUPPLIERS_IMPORT_MARGIN_PERCENT=0, SHOP_SUPPLIERS_IMPORT_REQUIRE_REVIEW=False
    )
    def test_no_review_activates_and_reimport_updates(self):
        self.seed_snapshot()
        self.run_command("--provider", "aix")
        self.run_command("--provider", "aix")
        product = Product.objects.get(slug="aix-sku-1")
        self.assertTrue(product.is_active)
        self.assertEqual(product.price, Decimal("8.00"))
        self.assertEqual(Product.objects.filter(slug="aix-sku-1").count(), 1)

    def test_dry_run_writes_nothing(self):
        with patch(
            "shop_suppliers.management.commands.sync_suppliers.CLIENTS", {"aix": _FakeCatalog}
        ):
            output = self.run_command("--provider", "aix", "--dry-run")
        self.assertEqual(Product.objects.count(), 0)
        self.assertEqual(SupplierProduct.objects.count(), 0)
        self.assertEqual(CatalogSyncLock.objects.count(), 0)
        self.assertIn("nothing was written", output)

    def test_missing_key_is_a_clear_error_and_makes_no_request(self):
        with patch(
            "shop_suppliers.management.commands.sync_suppliers.CLIENTS",
            {"aix": lambda: (_ for _ in ()).throw(SupplierConfigurationError("no key"))},
        ):
            with self.assertRaises(CommandError) as context:
                self.run_command("--provider", "aix", "--dry-run")
        self.assertIn("AIX_API_KEY", str(context.exception))

    def test_stale_supplier_products_are_marked_unavailable(self):
        SupplierProduct.objects.create(
            provider="aix",
            external_sku="gone",
            name="gone",
            supplier_price=1,
            supplier_stock=1,
            available=True,
            last_seen_sync=uuid.uuid4(),
        )
        locks, sync_row, service_clients, command_clients = self.sync_patches(_FakeCatalog)
        with locks, sync_row, service_clients, command_clients:
            self.run_command("--provider", "aix", "--sync")
        self.assertFalse(SupplierProduct.objects.get(provider="aix", external_sku="gone").available)
        self.assertTrue(SupplierProduct.objects.get(provider="aix", external_sku="sku-1").available)

    def test_empty_catalog_imports_nothing(self):
        locks, sync_row, service_clients, command_clients = self.sync_patches(_EmptyCatalog)
        with locks, sync_row, service_clients, command_clients:
            self.run_command("--provider", "aix")
        self.assertEqual(Product.objects.count(), 0)
