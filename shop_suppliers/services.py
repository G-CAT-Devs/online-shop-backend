"""Read-only catalog synchronization. There is deliberately no purchase path."""

import uuid

from django.core.exceptions import ImproperlyConfigured
from django.db import IntegrityError, connection, transaction
from django.views.decorators.debug import sensitive_variables

from .clients import AixClient, AkundingClient
from .models import CatalogSyncLock, Supplier, SupplierProduct

CLIENTS = {Supplier.AIX: AixClient, Supplier.AKUNDING: AkundingClient}


class SyncSuperseded(Exception):
    """A catalog fetch started before a more recent successful sync."""


def _supports_sync_locks():
    return connection.features.has_select_for_update


def _get_sync_lock(provider):
    # The savepoint allows a concurrent first creator to win cleanly.
    try:
        with transaction.atomic():
            CatalogSyncLock.objects.get_or_create(provider=provider)
    except IntegrityError:
        pass
    return CatalogSyncLock.objects.select_for_update().get(provider=provider)


@sensitive_variables()
def sync_catalog(provider, *, require_row_locks=True):
    """Fetch and atomically mirror metadata, never mutate shop Product stock.

    This is an operator-invoked function, not an API endpoint or scheduled task.
    A database-issued generation orders overlapping fetches without trusting
    worker clocks. A newer successful sync supersedes older ones even if an
    older fetch finishes last. A real row-locking database is required unless
    the caller explicitly opts out for single-process local development.
    """
    client = CLIENTS.get(provider)
    if client is None:
        raise ValueError("Unsupported supplier.")
    if require_row_locks and not _supports_sync_locks():
        raise ImproperlyConfigured("Catalog synchronization requires database row locks.")
    if connection.in_atomic_block:
        raise ImproperlyConfigured("Catalog synchronization must not run inside a transaction.")
    # Allocate monotonic start order in the DB, never from machine clocks.
    with transaction.atomic():
        lock = _get_sync_lock(provider)
        lock.generation += 1
        generation = lock.generation
        lock.save(update_fields=["generation"])
    products = client().list_products()  # network call outside any DB lock
    seen = set()
    for product in products:
        sku = product["external_sku"]
        if sku in seen:
            raise ValueError("Duplicate supplier SKU in catalog response.")
        seen.add(sku)

    sync_id = uuid.uuid4()
    with transaction.atomic():
        lock = _get_sync_lock(provider)
        if generation <= lock.last_successful_generation:
            raise SyncSuperseded("A newer catalog fetch has already been applied.")
        for product in products:
            SupplierProduct.objects.update_or_create(
                provider=provider,
                external_sku=product["external_sku"],
                defaults={**product, "last_seen_sync": sync_id},
            )
        SupplierProduct.objects.filter(provider=provider).exclude(last_seen_sync=sync_id).update(
            available=False
        )
        lock.last_successful_generation = generation
        lock.save(update_fields=["last_successful_generation"])
    return len(products)


def fulfill_order_item(*_args, **_kwargs):
    """Fail closed regardless of order state, settings, or purported approval."""
    raise NotImplementedError(
        "Supplier fulfillment is disabled pending a security-reviewed integration."
    )
