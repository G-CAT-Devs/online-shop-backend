"""Scheduled supplier catalog import: one shared path, serialized per provider."""

import uuid
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from shop.models import Product
from shop_suppliers import tasks
from shop_suppliers.catalog_import import import_available_products, record_run, slug_for
from shop_suppliers.models import CatalogSyncLock, CatalogSyncRun, SupplierProduct


def snapshot(provider="aix", sku="sku-1", price="8.00", available=True):
    return SupplierProduct.objects.create(
        provider=provider,
        external_sku=sku,
        name=f"Product {sku}",
        description="One month",
        supplier_price=Decimal(price),
        supplier_stock=5,
        available=available,
        last_seen_sync=uuid.uuid4(),
    )


@override_settings(
    SHOP_SUPPLIERS_IMPORT_MARGIN_PERCENT=25, SHOP_SUPPLIERS_IMPORT_REQUIRE_REVIEW=True
)
class ImportTests(TestCase):
    def test_import_creates_inactive_product_with_margin(self):
        snapshot()
        counts = import_available_products("aix", require_review=True)
        product = Product.objects.get(slug="aix-sku-1")
        self.assertEqual(counts, {"created": 1, "updated": 0, "deactivated": 0})
        self.assertEqual(product.price, Decimal("10.00"))
        self.assertEqual(product.currency, "USD")
        self.assertEqual(product.provider, "aix")
        self.assertEqual(product.external_sku, "sku-1")
        self.assertFalse(product.is_active)
        self.assertEqual(product.stock_quantity, 0)  # supplier stock is advisory

    def test_unavailable_snapshot_is_not_imported(self):
        snapshot(available=False)
        counts = import_available_products("aix", require_review=True)
        self.assertEqual(counts["created"], 0)
        self.assertFalse(Product.objects.exists())

    def test_reenable_and_deactivate_missing(self):
        snapshot(sku="kept")
        snapshot(sku="gone")
        import_available_products("aix", require_review=False)
        SupplierProduct.objects.filter(external_sku="gone").update(available=False)

        counts = import_available_products("aix", require_review=False, deactivate_missing=True)

        self.assertEqual(counts, {"created": 0, "updated": 1, "deactivated": 1})
        self.assertTrue(Product.objects.get(slug="aix-kept").is_active)
        self.assertFalse(Product.objects.get(slug="aix-gone").is_active)

    def test_other_providers_are_never_touched(self):
        snapshot(provider="akunding", sku="other")
        import_available_products("akunding", require_review=False)
        import_available_products("aix", require_review=False, deactivate_missing=True)
        self.assertTrue(Product.objects.get(slug="akunding-other").is_active)

    def test_slug_is_deterministic_and_bounded(self):
        self.assertEqual(slug_for("aix", "A 1/x"), "aix-a-1-x")
        self.assertLessEqual(len(slug_for("aix", "x" * 500)), 210)

    def test_record_run_keeps_success_and_error_state(self):
        started = timezone.now()
        record_run("aix", started_at=started, counts={"created": 1, "updated": 2, "deactivated": 0})
        run = CatalogSyncRun.objects.get(provider="aix")
        self.assertEqual((run.created_count, run.updated_count), (1, 2))
        self.assertIsNotNone(run.last_success_at)

        record_run("aix", started_at=started, error="SupplierTransportError: boom")
        run.refresh_from_db()
        self.assertIn("boom", run.last_error)
        self.assertEqual(run.created_count, 0)


@override_settings(SHOP_SUPPLIERS_IMPORT_REQUIRE_REVIEW=True)
class ScheduledTaskTests(TestCase):
    def _run(self, provider="aix"):
        with patch.object(tasks, "sync_catalog", return_value=1) as sync:
            result = tasks.sync_supplier_catalog(provider)
        return result, sync

    def test_sync_imports_snapshot_and_records_success(self):
        snapshot()
        result, sync = self._run()
        sync.assert_called_once_with("aix")
        self.assertIn("created", result)
        self.assertIsNotNone(CatalogSyncRun.objects.get(provider="aix").last_success_at)

    def test_second_tick_inside_cooldown_is_skipped(self):
        snapshot()
        self._run()
        result, sync = self._run()
        sync.assert_not_called()
        self.assertIn("skipped", result)

    def test_after_cooldown_runs_again(self):
        snapshot()
        self._run()
        CatalogSyncLock.objects.filter(provider="aix").update(
            last_run_at=timezone.now() - timedelta(hours=2)
        )
        result, sync = self._run()
        sync.assert_called_once()
        self.assertNotIn("skipped", result)

    def test_failure_is_recorded_and_reraised(self):
        with patch.object(tasks, "sync_catalog", side_effect=RuntimeError("supplier down")):
            with self.assertRaises(RuntimeError):
                tasks.sync_supplier_catalog("aix")
        run = CatalogSyncRun.objects.get(provider="aix")
        self.assertIn("supplier down", run.last_error)
        self.assertIsNone(run.last_success_at)

    def test_unknown_provider_is_rejected(self):
        with self.assertRaises(ValueError):
            tasks.sync_supplier_catalog("nope")
