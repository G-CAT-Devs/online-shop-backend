"""Celery tasks and shared implementations for shop operations."""

from __future__ import annotations

import logging
from datetime import timedelta

from celery import shared_task
from django.db.models import Exists, OuterRef
from django.utils import timezone

from shop.models import Order
from shop.services import Conflict, cancel_order
from shop_payments.models import Payment

logger = logging.getLogger(__name__)

DEFAULT_STALE_ORDER_BATCH_SIZE = 200


def cancel_stale_pending_orders(
    *, minutes: int, dry_run: bool = False, batch_size: int = DEFAULT_STALE_ORDER_BATCH_SIZE
) -> dict:
    """Cancel old pending orders without a Payment row.

    A `payment_pending` order, or any order with a Payment row, is intentionally
    excluded: its gateway result must be reconciled, never auto-cancelled. This
    function and the management command share the canonical cancel_order path,
    which atomically restores reserved stock and records InventoryMovement.
    """
    if isinstance(minutes, bool) or minutes <= 0:
        raise ValueError("minutes must be a positive integer")
    if isinstance(batch_size, bool) or batch_size <= 0:
        raise ValueError("batch_size must be a positive integer")

    cutoff = timezone.now() - timedelta(minutes=minutes)
    has_payment = Payment.objects.filter(order_id=OuterRef("pk"))
    stale = (
        Order.objects.filter(status=Order.Status.PENDING, created_at__lte=cutoff)
        .annotate(_has_payment=Exists(has_payment))
        .filter(_has_payment=False)
        .order_by("created_at", "pk")[:batch_size]
    )
    candidates = list(stale)
    if dry_run:
        return {"examined": len(candidates), "cancelled": 0, "conflicted": 0, "dry_run": True}

    cancelled = conflicted = 0
    for order in candidates:
        try:
            cancel_order(order=order, user=order.user)
            cancelled += 1
        except Conflict:
            # A concurrent request may have changed the state after selection.
            # Its payment/cancel outcome is preserved; continue with the batch.
            conflicted += 1
            logger.info("stale-order cancellation skipped after state change: %s", order.pk)

    result = {
        "examined": len(candidates),
        "cancelled": cancelled,
        "conflicted": conflicted,
        "dry_run": False,
    }
    if cancelled or conflicted:
        logger.info("stale pending order sweep: %s", result)
    return result


@shared_task(name="shop.cancel_stale_pending_orders")
def cancel_stale_pending_orders_task() -> dict:
    """Beat entry point; schedule settings choose the age threshold."""
    from django.conf import settings

    return cancel_stale_pending_orders(minutes=settings.SHOP_ORDERS_AUTOCANCEL_MINUTES)


__all__ = ["cancel_stale_pending_orders", "cancel_stale_pending_orders_task"]
