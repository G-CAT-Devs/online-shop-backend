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


def snapshot(provider="aix", sku="sku-1", price="8.00", available=True, stock=5):
    return SupplierProduct.objects.create(
        provider=provider,
        external_sku=sku,
        name=f"Product {sku}",
        description="One month",
        supplier_price=Decimal(price),
        supplier_stock=stock,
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
        self.assertEqual(counts, {"created": 1, "updated": 0, "deactivated": 0, "stock_changed": 0})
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

        self.assertEqual(counts, {"created": 0, "updated": 1, "deactivated": 1, "stock_changed": 0})
        self.assertTrue(Product.objects.get(slug="aix-kept").is_active)
        self.assertFalse(Product.objects.get(slug="aix-gone").is_active)

    def test_other_providers_are_never_touched(self):
        snapshot(provider="akunding", sku="other")
        import_available_products("akunding", require_review=False)
        import_available_products("aix", require_review=False, deactivate_missing=True)
        self.assertTrue(Product.objects.get(slug="akunding-other").is_active)

    def test_a_changed_supplier_description_clears_the_stale_translation(self):
        snapshot(sku="sku-1")
        import_available_products("aix", require_review=False)
        Product.objects.filter(slug="aix-sku-1").update(description_fa="توضیح قبلی")

        # An unchanged description keeps the stored Persian translation.
        import_available_products("aix", require_review=False)
        self.assertEqual(Product.objects.get(slug="aix-sku-1").description_fa, "توضیح قبلی")

        # A changed source description makes the translation stale.
        SupplierProduct.objects.filter(external_sku="sku-1").update(description="Two months")
        import_available_products("aix", require_review=False)
        product = Product.objects.get(slug="aix-sku-1")
        self.assertEqual(product.description, "Two months")
        self.assertEqual(product.description_fa, "")

    def test_zero_stock_snapshot_creates_no_product(self):
        snapshot(stock=0)
        counts = import_available_products("aix", require_review=False)
        self.assertEqual(counts, {"created": 0, "updated": 0, "deactivated": 0, "stock_changed": 0})
        self.assertFalse(Product.objects.exists())

    def test_zero_stock_snapshot_does_not_revive_a_hidden_product(self):
        # A product that was imported earlier must stay hidden while stock is 0.
        snapshot(stock=5)
        import_available_products("aix", require_review=False)
        SupplierProduct.objects.filter(external_sku="sku-1").update(supplier_stock=0)

        counts = import_available_products("aix", require_review=False)

        self.assertEqual(counts, {"created": 0, "updated": 0, "deactivated": 1, "stock_changed": 0})
        product = Product.objects.get(slug="aix-sku-1")
        self.assertFalse(product.is_active)
        # Hiding is not a delete: the row still exists (PROTECTed by order items).
        self.assertEqual(Product.objects.count(), 1)

    def test_zero_stock_hiding_is_independent_of_deactivate_missing(self):
        snapshot(stock=0)
        snapshot(sku="kept", stock=5)
        import_available_products("aix", require_review=False, deactivate_missing=False)
        self.assertFalse(Product.objects.filter(slug="aix-sku-1").exists())
        self.assertTrue(Product.objects.get(slug="aix-kept").is_active)

    def test_restored_stock_reactivates_the_product(self):
        snapshot(stock=5)
        import_available_products("aix", require_review=False)
        SupplierProduct.objects.filter(external_sku="sku-1").update(supplier_stock=0)
        import_available_products("aix", require_review=False)
        self.assertFalse(Product.objects.get(slug="aix-sku-1").is_active)

        SupplierProduct.objects.filter(external_sku="sku-1").update(supplier_stock=4)
        counts = import_available_products("aix", require_review=False)

        self.assertEqual(counts, {"created": 0, "updated": 1, "deactivated": 0, "stock_changed": 0})
        self.assertTrue(Product.objects.get(slug="aix-sku-1").is_active)

    def test_restored_stock_with_require_review_stays_inactive(self):
        snapshot(stock=5)
        import_available_products("aix", require_review=False)
        SupplierProduct.objects.filter(external_sku="sku-1").update(supplier_stock=0)
        import_available_products("aix", require_review=False)
        self.assertFalse(Product.objects.get(slug="aix-sku-1").is_active)

        SupplierProduct.objects.filter(external_sku="sku-1").update(supplier_stock=3)
        counts = import_available_products("aix", require_review=True)

        self.assertEqual(counts, {"created": 0, "updated": 1, "deactivated": 0, "stock_changed": 0})
        self.assertFalse(Product.objects.get(slug="aix-sku-1").is_active)

    def test_restored_stock_creates_the_product_when_it_was_never_imported(self):
        # The zero-stock run created nothing; the return has to create it.
        snapshot(stock=0)
        import_available_products("aix", require_review=False)
        self.assertFalse(Product.objects.exists())

        SupplierProduct.objects.filter(external_sku="sku-1").update(supplier_stock=7)
        counts = import_available_products("aix", require_review=False)

        self.assertEqual(counts, {"created": 1, "updated": 0, "deactivated": 0, "stock_changed": 0})
        self.assertTrue(Product.objects.get(slug="aix-sku-1").is_active)

    def test_zero_stock_hiding_does_not_touch_another_provider(self):
        snapshot(provider="akunding", sku="other")
        import_available_products("akunding", require_review=False)
        self.assertTrue(Product.objects.get(slug="akunding-other").is_active)

        # aix has a zero-stock SKU only; its sweep must not hide the akunding row.
        snapshot(provider="aix", sku="mine", stock=0)
        counts = import_available_products("aix", require_review=False, deactivate_missing=True)

        self.assertEqual(counts, {"created": 0, "updated": 0, "deactivated": 0, "stock_changed": 0})
        self.assertFalse(Product.objects.filter(provider="aix").exists())
        self.assertTrue(Product.objects.get(slug="akunding-other").is_active)

    def test_sync_stock_mirrors_supplier_stock_as_audited_delta(self):
        from shop.models import InventoryMovement

        snapshot(price="8.00")
        import_available_products("aix", require_review=False)
        product = Product.objects.get(slug="aix-sku-1")
        self.assertEqual(product.stock_quantity, 0)

        counts = import_available_products("aix", require_review=False, sync_stock=True)

        product.refresh_from_db()
        self.assertEqual(product.stock_quantity, 5)
        self.assertEqual(counts["stock_changed"], 1)
        movement = InventoryMovement.objects.get(kind="adjustment")
        self.assertEqual(movement.delta, 5)
        self.assertIn("supplier sync", movement.note)

        # Supplier stock drops: the delta is negative and audited.
        SupplierProduct.objects.filter(external_sku="sku-1").update(supplier_stock=2)
        import_available_products("aix", require_review=False, sync_stock=True)
        product.refresh_from_db()
        self.assertEqual(product.stock_quantity, 2)
        self.assertEqual(InventoryMovement.objects.filter(kind="adjustment").count(), 2)

        # Unchanged supplier stock writes nothing.
        counts = import_available_products("aix", require_review=False, sync_stock=True)
        self.assertEqual(counts["stock_changed"], 0)

    def test_stock_sync_never_overwrites_a_concurrent_reservation(self):
        from shop.models import InventoryMovement

        snapshot()
        import_available_products("aix", require_review=False, sync_stock=True)
        product = Product.objects.get(slug="aix-sku-1")
        # Simulate a sale between the snapshot read and the stock write: the
        # product now has 3 sellable and 2 committed units.
        Product.objects.filter(pk=product.pk).update(stock_quantity=3, committed_quantity=2)

        import_available_products("aix", require_review=False, sync_stock=True)

        product.refresh_from_db()
        # The target (5) is applied on top of the reserved row, not by
        # overwriting it with a value read earlier.
        self.assertEqual(product.stock_quantity, 5)
        self.assertEqual(product.committed_quantity, 2)
        # Only the 3 -> 5 correction is audited; the first sync already had 5.
        self.assertEqual(InventoryMovement.objects.filter(kind="adjustment").count(), 1)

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
