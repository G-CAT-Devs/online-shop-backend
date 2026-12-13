"""Transactional inventory/order operations.

Only this module and a future payment service should change order state. Payment
initiation must atomically claim pending -> payment_pending *before* a gateway
request; payment_pending cannot be cancelled without reconciliation.
"""

import hashlib
import json
import sqlite3
import time
from decimal import Decimal

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, OperationalError, connection, transaction
from django.db.models import F
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import APIException

from .models import (
    MAX_AMOUNT,
    MAX_STOCK,
    Category,
    InventoryMovement,
    Order,
    OrderIdempotency,
    OrderItem,
    Product,
    validate_amount,
)


class Conflict(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_code = "conflict"
    default_detail = "The request conflicts with the current state."


class InventoryBusy(APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_code = "inventory_busy"
    default_detail = "Inventory is busy; retry the request."
    wait = 1


# sqlite3 exposes these constants only on newer Python versions; the numeric
# values are fixed by the SQLite ABI, so keep a fallback for Python 3.10.
_SQLITE_BUSY = getattr(sqlite3, "SQLITE_BUSY", 5)
_SQLITE_LOCKED = getattr(sqlite3, "SQLITE_LOCKED", 6)


def sqlite_locked_error(error):
    """True if a database error means SQLite busy/locked (retryable).

    ``sqlite_errorcode`` exists only on Python 3.11+, so Python 3.10 falls back
    to the exception class and message SQLite itself produces.
    """
    if connection.vendor != "sqlite":
        return False
    cause = error.__cause__
    code = getattr(cause, "sqlite_errorcode", None)
    if code is not None:
        return (code & 0xFF) in (_SQLITE_BUSY, _SQLITE_LOCKED)
    message = str(cause or error).lower()
    return "database is locked" in message or "database table is locked" in message


def _sqlite_busy(error):
    return sqlite_locked_error(error)


def idempotency_key_digest(key):
    # Header values are deliberately not persisted or logged. Printable ASCII
    # makes transport and case-sensitive comparison deterministic across servers.
    if (
        not isinstance(key, str)
        or not 1 <= len(key) <= 128
        or any(not "!" <= char <= "~" for char in key)
    ):
        raise serializers.ValidationError(
            {"Idempotency-Key": "Provide 1 to 128 visible ASCII characters with no spaces."}
        )
    return hashlib.sha256(key.encode("ascii")).hexdigest()


def order_request_digest(items):
    normalized = sorted((str(item["product"]), item["quantity"]) for item in items)
    encoded = json.dumps(normalized, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


# A wallet top-up is an order with no catalog items. It must never collide with
# a real product order under the same idempotency key, and it carries no stock.
TOPUP_MARKER = "wallet-topup"


def topup_request_digest(amount, currency):
    encoded = f"{TOPUP_MARKER}:{currency}:{amount}".encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def create_topup_order(*, user, amount, currency, key):
    """A payable order that only credits the wallet once the gateway confirms.

    No product, no stock, no inventory movement: the money is real only after the
    payment is settled by the same audited ledger every product order uses.
    """
    from .models import validate_amount

    validate_amount(amount, currency, "amount")
    amount = Decimal(amount)
    if amount <= 0:
        raise serializers.ValidationError({"amount": "The amount must be positive."})
    key_digest = idempotency_key_digest(key)
    request_digest = topup_request_digest(amount, currency)
    return _retry_sqlite_busy(
        lambda: _create_topup_once(user, amount, currency, key_digest, request_digest)
    )


def _create_topup_once(user, amount, currency, key_digest, request_digest):
    with transaction.atomic():
        try:
            with transaction.atomic():
                claim = OrderIdempotency.objects.create(
                    user=user, key_digest=key_digest, request_digest=request_digest
                )
            created = True
        except IntegrityError:
            claim = (
                OrderIdempotency.objects.select_for_update()
                .filter(user=user, key_digest=key_digest)
                .first()
            )
            if claim is None:
                raise
            created = False
        if not created:
            if claim.request_digest != request_digest:
                raise Conflict("Idempotency-Key was already used for a different request.")
            if claim.order_id is None:
                raise Conflict("The top-up request is not available; contact support.")
            return claim.order, False
        order = Order.objects.create(user=user, currency=currency, total_amount=amount)
        claim.order = order
        claim.save(update_fields=["order", "updated_at"])
        return order, True


def create_order(*, user, items, key):
    """Reserve every line or none. Replays bypass current catalog/stock checks."""
    # Validate here as well as in the HTTP serializer so direct service callers
    # cannot accidentally decrement by a negative quantity or bypass uniqueness.
    from .serializers import OrderCreateSerializer

    validator = OrderCreateSerializer(data={"items": items})
    validator.is_valid(raise_exception=True)
    items = validator.validated_data["items"]
    key_digest = idempotency_key_digest(key)
    request_digest = order_request_digest(items)

    return _retry_sqlite_busy(lambda: _create_order_once(user, items, key_digest, request_digest))


def _retry_sqlite_busy(operation):
    for attempt in range(5):
        try:
            return operation()
        except OperationalError as error:
            if not _sqlite_busy(error):
                raise
            if attempt == 4 or connection.in_atomic_block:
                # Avoid chaining the database exception: the project-wide error
                # handler must never include SQL or any request content in logs.
                raise InventoryBusy() from None
            time.sleep(0.02 * (2**attempt))


def _create_order_once(user, items, key_digest, request_digest):
    # In SQLite, a read before a write creates a deferred transaction upgrade
    # race. Make the first statement an INSERT. A duplicate uses a savepoint so
    # the winner can be fetched safely after its commit.
    with transaction.atomic():
        try:
            with transaction.atomic():
                claim = OrderIdempotency.objects.create(
                    user=user, key_digest=key_digest, request_digest=request_digest
                )
            created = True
        except IntegrityError:
            # Re-raise unrelated database failures rather than masking them.
            claim = (
                OrderIdempotency.objects.select_for_update()
                .filter(user=user, key_digest=key_digest)
                .first()
            )
            if claim is None:
                raise
            created = False
        if not created:
            if claim.request_digest != request_digest:
                raise Conflict("Idempotency-Key was already used for a different order request.")
            if claim.order_id is None:
                raise Conflict("The order request is not available; contact support.")
            return claim.order, False

        total = Decimal("0")
        currency = None
        snapshots = []
        # Acquire resource classes in a consistent order. Product locks protect
        # availability and the exact catalog values being snapshotted.
        requested = {item["product"]: item["quantity"] for item in items}
        # Locking Category after Product can deadlock with a concurrent FK insert
        # acquiring a category key-share lock. Pre-read category IDs and acquire
        # category locks first, then product locks, all in deterministic order.
        expected_categories = dict(
            Product.objects.filter(pk__in=requested).values_list("pk", "category_id")
        )
        if len(expected_categories) != len(requested):
            raise serializers.ValidationError({"items": "A product is unavailable."})
        categories = {
            category.pk: category
            for category in Category.objects.select_for_update()
            .filter(pk__in=set(expected_categories.values()))
            .order_by("pk")
        }
        products = list(Product.objects.select_for_update().filter(pk__in=requested).order_by("pk"))
        if len(products) != len(requested):
            raise serializers.ValidationError({"items": "A product is unavailable."})
        for product in products:
            # A recategorization that races the pre-read must not bypass the
            # category lock or active filter; fail safely and allow a retry.
            if product.category_id != expected_categories[product.pk]:
                raise Conflict("The catalog changed during ordering; retry the request.")
            if not product.is_active or not categories[product.category_id].is_active:
                raise serializers.ValidationError({"items": "A product is unavailable."})
            quantity = requested[product.pk]
            if currency is None:
                currency = product.currency
            if product.currency != currency:
                raise serializers.ValidationError(
                    {"items": "All items must use the same currency."}
                )
            try:
                validate_amount(product.price, product.currency, "price")
            except DjangoValidationError as exc:
                raise serializers.ValidationError(
                    {"items": "A product has an invalid price."}
                ) from exc
            line_total = product.price * quantity
            total += line_total
            if line_total > MAX_AMOUNT or total > MAX_AMOUNT:
                raise serializers.ValidationError(
                    {"items": "The order total exceeds the allowed limit."}
                )

            # No JOIN here: the stock predicate must remain directly on UPDATE,
            # not inside a subquery that could be evaluated before a row-lock wait.
            changed = Product.objects.filter(
                pk=product.pk,
                is_active=True,
                stock_quantity__gte=quantity,
            ).update(
                stock_quantity=F("stock_quantity") - quantity,
                committed_quantity=F("committed_quantity") + quantity,
                updated_at=timezone.now(),
            )
            if changed != 1:
                raise serializers.ValidationError(
                    {"items": "Insufficient stock or product unavailable."}
                )
            snapshots.append((product, quantity, line_total))

        order = Order.objects.create(user=user, currency=currency, total_amount=total)
        for product, quantity, line_total in snapshots:
            OrderItem.objects.create(
                order=order,
                product=product,
                product_name=product.name,
                quantity=quantity,
                unit_price=product.price,
                total_price=line_total,
                provider=product.provider,
                external_sku=product.external_sku,
            )
            InventoryMovement.objects.create(
                product=product,
                order=order,
                actor=user,
                kind=InventoryMovement.Kind.RESERVATION,
                delta=-quantity,
            )
        claim.order = order
        claim.save(update_fields=["order", "updated_at"])
        return order, True


def cancel_order(*, order, user):
    """Restore inventory exactly once if, and only if, pending was claimed."""
    return _retry_sqlite_busy(lambda: _cancel_order_once(order, user))


def _cancel_order_once(order, user):
    with transaction.atomic():
        changed = Order.objects.filter(pk=order.pk, user=user, status=Order.Status.PENDING).update(
            status=Order.Status.CANCELLED, updated_at=timezone.now()
        )
        if changed != 1:
            raise Conflict(
                "Only pending orders can be cancelled; payment may require reconciliation."
            )
        # Use the same product order as creation to limit lock contention.
        for item in order.items.order_by("product_id"):
            changed = Product.objects.filter(
                pk=item.product_id, committed_quantity__gte=item.quantity
            ).update(
                stock_quantity=F("stock_quantity") + item.quantity,
                committed_quantity=F("committed_quantity") - item.quantity,
                updated_at=timezone.now(),
            )
            if changed != 1:
                # Unexpected ledger inconsistency: roll back status AND every
                # stock change; never silently lose or duplicate reserved stock.
                raise Conflict("Inventory is inconsistent; contact support.")
            InventoryMovement.objects.create(
                product_id=item.product_id,
                order=order,
                actor=user,
                kind=InventoryMovement.Kind.CANCELLATION,
                delta=item.quantity,
            )
        order.refresh_from_db()
        return order


def adjust_stock(*, product, delta, actor, note):
    """Staff-only entry point: caller must enforce admin permissions."""
    if (
        isinstance(delta, bool)
        or not isinstance(delta, int)
        or delta == 0
        or abs(delta) > MAX_STOCK
    ):
        raise DjangoValidationError("Enter a nonzero stock adjustment in range.")
    if not note or not note.strip():
        raise DjangoValidationError("A reason for the stock adjustment is required.")
    with transaction.atomic():
        query = Product.objects.filter(pk=product.pk)
        if delta < 0:
            query = query.filter(stock_quantity__gte=-delta)
        else:
            query = query.filter(stock_quantity__lte=MAX_STOCK - delta - F("committed_quantity"))
        changed = query.update(
            stock_quantity=F("stock_quantity") + delta, updated_at=timezone.now()
        )
        if changed != 1:
            raise DjangoValidationError("Adjustment exceeds available stock or capacity.")
        return InventoryMovement.objects.create(
            product=product,
            kind=InventoryMovement.Kind.ADJUSTMENT,
            delta=delta,
            actor=actor,
            note=note.strip(),
        )


def set_available_stock(*, product, target, actor, note):
    """Set sellable stock to ``target`` for an external catalog sync.

    The update is a delta inside a transaction with a row lock, so a
    concurrent reservation cannot be lost: the delta is computed from the
    locked row and applied atomically. Every change is an audited
    ``InventoryMovement``. Returns the applied delta (0 when unchanged).
    """
    if isinstance(target, bool) or not isinstance(target, int) or target < 0 or target > MAX_STOCK:
        raise DjangoValidationError("Target stock must be a non-negative integer in range.")
    if not note or not note.strip():
        raise DjangoValidationError("A reason for the stock change is required.")
    with transaction.atomic():
        locked = Product.objects.select_for_update().get(pk=product.pk)
        delta = target - locked.stock_quantity
        if delta == 0:
            return 0
        if delta > 0 and locked.stock_quantity > MAX_STOCK - delta - locked.committed_quantity:
            raise DjangoValidationError("Target exceeds stock capacity.")
        changed = Product.objects.filter(pk=locked.pk).update(
            stock_quantity=target, updated_at=timezone.now()
        )
        if changed != 1:
            raise DjangoValidationError("Product disappeared during the stock change.")
        InventoryMovement.objects.create(
            product_id=locked.pk,
            kind=InventoryMovement.Kind.ADJUSTMENT,
            delta=delta,
            actor=actor,
            note=note.strip(),
        )
        return delta
