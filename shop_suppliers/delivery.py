"""Recording a delivery and releasing it to its owner.

This is deliberately **manual-first**. Staff attach the code or invite that the
supplier issued, and the buyer — and only the buyer — can read it back. Nothing
here spends supplier money: placing the supplier order stays an explicit,
separately reviewed action.

The rules that keep this safe:

1. A delivery can only be recorded for an order that the **payment ledger** says
   is paid. ``order.status`` alone is a state flag; the payment row is the proof.
2. The code is encrypted before it is stored and never appears in logs, the
   admin list, or an error message.
3. The read path returns the code to the exact owner, after the same ledger
   check, and answers 404 for everybody else — staff included.
4. Recording twice does not duplicate the codes: the item ends up delivered once.
"""

from __future__ import annotations

import logging

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from shop.models import Order

from .crypto import decrypt_delivery, encrypt_delivery
from .models import EncryptedDelivery, Fulfillment

logger = logging.getLogger(__name__)

MAX_CODES = 20
MAX_CODE_LENGTH = 2000


class DeliveryError(Exception):
    """A delivery request that must be refused."""


class NotPaid(DeliveryError):
    """The order is not proven paid by the payment ledger."""


class NotOwner(DeliveryError):
    """The caller is not the buyer of this order item."""


def _payment_is_settled(order) -> bool:
    """True only when the payment ledger confirms this order was paid.

    The payment app settles an order from a verified gateway callback, under a
    row lock. Reading that row is the difference between "the status says paid"
    and "money was actually taken".
    """
    try:
        from shop_payments.models import Payment
    except ImportError:  # pragma: no cover - payments app is part of this project
        return False
    return Payment.objects.filter(order=order).exclude(status="").filter(
        status=Payment.Status.PAID
    ).exists()


def _clean_codes(codes):
    if isinstance(codes, str):
        codes = [codes]
    cleaned = []
    for code in codes or []:
        if not isinstance(code, str):
            raise DeliveryError("Each delivery entry must be text.")
        text = code.strip()
        if not text:
            continue
        if len(text) > MAX_CODE_LENGTH:
            raise DeliveryError(f"A delivery entry exceeds {MAX_CODE_LENGTH} characters.")
        cleaned.append(text)
    if not cleaned:
        raise DeliveryError("At least one delivery entry is required.")
    if len(cleaned) > MAX_CODES:
        raise DeliveryError(f"At most {MAX_CODES} delivery entries are allowed.")
    return cleaned


@transaction.atomic
def record_delivery(order_item, codes, *, actor=None):
    """Attach the delivered codes to one order item and mark it delivered.

    Idempotent: calling it again replaces the stored codes rather than creating a
    second delivery, and re-marks nothing that is already consistent.
    """
    order_item = type(order_item).objects.select_for_update().get(pk=order_item.pk)
    order = Order.objects.select_for_update().get(pk=order_item.order_id)

    if order.status not in ("paid", "fulfilled"):
        raise NotPaid("This order is not marked paid.")
    if not _payment_is_settled(order):
        raise NotPaid("The payment ledger does not confirm this order.")

    cleaned = _clean_codes(codes)
    ciphertext = encrypt_delivery(cleaned)

    fulfillment, _created = Fulfillment.objects.select_for_update().get_or_create(
        order_item=order_item
    )
    EncryptedDelivery.objects.update_or_create(
        fulfillment=fulfillment, defaults={"ciphertext": ciphertext}
    )
    if fulfillment.status != Fulfillment.Status.DELIVERED:
        fulfillment.status = Fulfillment.Status.DELIVERED
        fulfillment.save(update_fields=["status", "updated_at"])

    _maybe_fulfil_order(order)
    return fulfillment


def _maybe_fulfil_order(order):
    """Move the order to ``fulfilled`` once every item has been delivered."""
    items = list(order.items.all())
    if not items:
        return
    delivered = Fulfillment.objects.filter(
        order_item__in=items, status=Fulfillment.Status.DELIVERED
    ).count()
    if delivered < len(items):
        return
    changed = Order.objects.filter(pk=order.pk, status="paid").update(
        status="fulfilled", updated_at=timezone.now()
    )
    if changed == 1:
        logger.info("order %s fulfilled", order.pk)


def _owner_item(order_item_id, user):
    """The item, only when ``user`` owns its order. Never distinguishes why not."""
    from shop.models import OrderItem

    try:
        item = OrderItem.objects.select_related("order").get(pk=order_item_id)
    except (OrderItem.DoesNotExist, ValidationError, ValueError):
        raise NotOwner("Not found.") from None
    if item.order.user_id != getattr(user, "pk", None):
        raise NotOwner("Not found.")
    return item


def read_delivery(order_item_id, user):
    """Return the delivered codes for the owner of a paid order item."""
    item = _owner_item(order_item_id, user)
    order = item.order

    if order.status not in ("paid", "fulfilled"):
        raise NotOwner("Not found.")
    if not _payment_is_settled(order):
        raise NotOwner("Not found.")

    fulfillment = Fulfillment.objects.filter(
        order_item=item, status=Fulfillment.Status.DELIVERED
    ).first()
    if fulfillment is None:
        raise NotOwner("Not found.")

    stored = EncryptedDelivery.objects.filter(fulfillment=fulfillment).first()
    if stored is None:
        raise NotOwner("Not found.")

    try:
        codes = decrypt_delivery(bytes(stored.ciphertext))
    except Exception:  # noqa: BLE001 - never leak key/crypto details to a user
        logger.error("could not decrypt a delivery for order_item %s", item.pk)
        raise DeliveryError("The delivery could not be read.") from None
    return {"order_item": str(item.pk), "codes": codes, "delivered": True}


__all__ = [
    "DeliveryError",
    "NotOwner",
    "NotPaid",
    "read_delivery",
    "record_delivery",
]
