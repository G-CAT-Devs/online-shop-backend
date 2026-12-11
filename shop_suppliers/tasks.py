"""Scheduled supplier catalog sync (Celery beat, hourly by default).

Runs ``services.sync_catalog`` (read-only supplier GETs) and then imports the
fresh snapshot into the shop catalog. Every run is serialized per provider with
a database row lock, so overlapping schedules or a slow supplier can never run
twice at once; a lock that is still held means "another run is in progress",
not an error.

The lock is held only for the run bookkeeping, never across the supplier call:
a crash must not leave the provider locked until the connection dies, and the
``sync_catalog`` generation mechanism already orders overlapping fetches.
"""

from __future__ import annotations

import logging

from celery import shared_task
from django.conf import settings
from django.db import OperationalError, transaction
from django.utils import timezone

from shop_suppliers.catalog_import import import_available_products, record_run
from shop_suppliers.models import CatalogSyncLock, Supplier
from shop_suppliers.services import SyncSuperseded, sync_catalog

logger = logging.getLogger(__name__)

MIN_INTERVAL = timezone.timedelta(minutes=30)


def _claim_run(provider: str, started_at) -> bool:
    """Reserve this provider for the current run; False means skip.

    Held only for the short claim transaction: ``nowait`` turns a concurrent
    run into a clean skip, and the persisted ``last_run_at`` covers the rest
    of the interval even if a worker dies mid-run.
    """
    CatalogSyncLock.objects.get_or_create(provider=provider)
    try:
        with transaction.atomic():
            lock = CatalogSyncLock.objects.select_for_update(nowait=True).get(provider=provider)
            if lock.last_run_at and started_at - lock.last_run_at < MIN_INTERVAL:
                return False
            lock.last_run_at = started_at
            lock.save(update_fields=["last_run_at"])
            return True
    except OperationalError:
        return False


@shared_task(name="shop_suppliers.sync_supplier_catalog")
def sync_supplier_catalog(provider: str) -> str:
    """Sync one provider and import it; returns a short outcome for the log."""
    if provider not in Supplier.values:
        raise ValueError("Unsupported supplier.")
    started_at = timezone.now()
    if not _claim_run(provider, started_at):
        return f"{provider}: skipped (ran or running within {MIN_INTERVAL})"
    try:
        sync_catalog(provider)
        # With review required, newly created products stay inactive; stock is
        # still mirrored so a reviewed activation never shows "0 in stock".
        counts = import_available_products(
            provider,
            require_review=settings.SHOP_SUPPLIERS_IMPORT_REQUIRE_REVIEW,
            deactivate_missing=True,
            sync_stock=True,
        )
    except SyncSuperseded:
        return f"{provider}: superseded by a newer sync"
    except Exception as exc:
        # Outside any failed transaction: a rollback cannot lose the record.
        record_run(provider, started_at=started_at, error=f"{type(exc).__name__}: {exc}")
        logger.exception("supplier catalog sync failed for %s", provider)
        raise
    record_run(provider, started_at=started_at, counts=counts)
    logger.info("supplier catalog sync for %s: %s", provider, counts)
    return f"{provider}: {counts}"
