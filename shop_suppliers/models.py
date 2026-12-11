"""Supplier-owned snapshots and inert fulfillment scaffolding.

No model here is registered in the Django admin. Purchase/transition services are
intentionally absent: see README.md before extending these models.
"""

import uuid

from django.db import models


class Supplier(models.TextChoices):
    AIX = "aix", "AIX"
    AKUNDING = "akunding", "Akunding"


class SupplierProduct(models.Model):
    """An advisory supplier snapshot, never the shop's reserved inventory."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    provider = models.CharField(max_length=16, choices=Supplier.choices)
    external_sku = models.CharField(max_length=255)
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    supplier_price = models.DecimalField(max_digits=20, decimal_places=8)
    currency = models.CharField(max_length=4, default="USDT", editable=False)
    supplier_stock = models.PositiveIntegerField()
    available = models.BooleanField(default=False)
    last_seen_sync = models.UUIDField(editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("provider", "external_sku"), name="supplier_product_key"
            )
        ]


class CatalogSyncLock(models.Model):
    """One row per provider to serialize applying completed catalog fetches."""

    provider = models.CharField(max_length=16, choices=Supplier.choices, primary_key=True)
    generation = models.PositiveBigIntegerField(default=0, editable=False)
    last_successful_generation = models.PositiveBigIntegerField(default=0, editable=False)
    # Set by the scheduled sync; keeps overlapping runs out even when a supplier
    # request is slow (the row lock is held for the whole run).
    last_run_at = models.DateTimeField(null=True, blank=True)


class CatalogSyncRun(models.Model):
    """Last outcome of the scheduled supplier -> shop catalog import per provider.

    Written by the ``sync_supplier_catalog`` task so an operator can tell
    "nothing changed" from "has not run since 09:00".
    """

    provider = models.CharField(max_length=16, choices=Supplier.choices, primary_key=True)
    last_started_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=300, blank=True, default="")
    created_count = models.PositiveIntegerField(default=0)
    updated_count = models.PositiveIntegerField(default=0)
    deactivated_count = models.PositiveIntegerField(default=0)

    def __str__(self) -> str:
        return f"{self.provider}: {self.last_success_at or 'never'}"


class Fulfillment(models.Model):
    """Inert persistence scaffold, not permission to place an external order.

    Future fulfillment code must create a row transactionally before any POST,
    lock it when acquiring work, keep its request UUID and purchase parameters
    immutable on retries, and safely reconcile unknown outcomes. Currently no
    code in this app initiates a supplier purchase or changes this state.
    """

    class Status(models.TextChoices):
        CREATED = "created", "Created"
        PURCHASING = "purchasing", "Purchasing at the supplier"
        DELIVERED = "delivered", "Delivered"
        REVIEW = "review", "Needs a human"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order_item = models.OneToOneField(
        "shop.OrderItem", on_delete=models.PROTECT, related_name="supplier_fulfillment"
    )
    request_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.CREATED)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class EncryptedDelivery(models.Model):
    """Opaque Fernet ciphertext in a separate table; never put plaintext here."""

    fulfillment = models.OneToOneField(
        Fulfillment, on_delete=models.PROTECT, primary_key=True, related_name="encrypted_delivery"
    )
    ciphertext = models.BinaryField(editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
