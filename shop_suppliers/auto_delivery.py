"""Automatic delivery: buy from the supplier the moment an order is paid.

This spends real money, so every rule here exists to make a double purchase
impossible and a silent failure impossible.

Flow for a paid order:

    for each item without a stored delivery:
        lock the Fulfillment row
        skip if it is already delivered or currently purchasing (a lease)
        mark purchasing, persist the idempotency key
        POST the supplier order OUTSIDE the lock
        store the codes encrypted, mark delivered
        on any doubt: mark review and alert a human — never retry by itself

Rules that must not be relaxed:

1. **Exactly one purchase per item.** The idempotency key is persisted before the
   external call and reused on any retry, so the supplier de-duplicates.
2. **Never retry an unknown outcome.** A timeout may have bought the item. It goes
   to ``review`` and a human reconciles with the supplier.
3. **Balance and stock are checked first.** A purchase that cannot be afforded is
   not attempted; the order stays ``paid`` and a human is told.
4. **Only the buyer ever reads a code**, and only through the delivery endpoint.
"""

from __future__ import annotations

import json
import logging

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from shop.models import Order

from . import crypto
from .models import EncryptedDelivery, Fulfillment, SupplierProduct

logger = logging.getLogger(__name__)

AKUNDING_BASE = "https://akunding.shop/api"
AKUNDING_PRODUCTS = AKUNDING_BASE + "/v1/products"
AKUNDING_ORDERS = AKUNDING_BASE + "/v1/orders"
AKUNDING_ME = AKUNDING_BASE + "/v1/me"

CONNECT_TIMEOUT = 3.0
READ_TIMEOUT = 20.0
MAX_BODY = 262144


class PurchaseUncertain(Exception):
    """The supplier may have taken the order; never retry automatically."""


class PurchaseRefused(Exception):
    """The supplier said no, in a way that proves nothing was purchased."""


def _pool():
    import ssl

    import urllib3

    context = ssl.create_default_context()
    return urllib3.PoolManager(ssl_context=context, retries=False)


def _api_key(provider: str) -> str:
    if provider == "akunding":
        key = getattr(settings, "SHOP_SUPPLIERS_AKUNDING_API_KEY", "") or ""
        if len(key) > 16:
            return key
    raise PurchaseRefused("No supplier credential is configured.")


def _request(method: str, url: str, *, provider: str, body: dict | None = None,
             headers: dict | None = None):
    import urllib3

    request_headers = {
        "Authorization": "Bearer " + _api_key(provider),
        "Accept": "application/json",
        "User-Agent": "gcat-shop/1.0",
    }
    if headers:
        request_headers.update(headers)
    payload = None
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        request_headers["Content-Type"] = "application/json"

    pool = _pool()
    try:
        response = pool.request(
            method,
            url,
            body=payload,
            headers=request_headers,
            timeout=urllib3.util.Timeout(connect=CONNECT_TIMEOUT, read=READ_TIMEOUT),
            redirect=False,
            preload_content=False,
        )
        raw = response.read(MAX_BODY + 1)
        status = response.status
        response.release_conn()
    except (urllib3.exceptions.HTTPError, OSError):
        # Any transport failure is ambiguous: the supplier may have processed it.
        raise PurchaseUncertain("supplier request failed") from None

    if len(raw) > MAX_BODY:
        raise PurchaseUncertain("supplier response too large")
    try:
        data = json.loads(raw.decode("utf-8")) if raw else None
    except (UnicodeDecodeError, ValueError):
        raise PurchaseUncertain("supplier response unreadable") from None
    return status, data


def supplier_balance(provider: str) -> float:
    status, data = _request("GET", AKUNDING_ME, provider=provider)
    if status != 200 or not isinstance(data, dict):
        raise PurchaseUncertain("could not read the supplier balance")
    try:
        return float(data.get("balance"))
    except (TypeError, ValueError):
        raise PurchaseUncertain("supplier balance unreadable") from None


def _extract_codes(data) -> list[str]:
    """Pull the delivered material out of an Akunding order response.

    The payload shape is not documented in the material we have, so this accepts
    the shapes that appear in practice and refuses anything else instead of
    storing a guess.
    """
    if not isinstance(data, dict):
        raise PurchaseUncertain("unexpected supplier payload")
    items = data.get("items") or data.get("codes") or data.get("data")
    codes: list[str] = []
    if isinstance(items, str) and items.strip():
        codes.append(items.strip())
    elif isinstance(items, list):
        for entry in items:
            if isinstance(entry, str) and entry.strip():
                codes.append(entry.strip())
            elif isinstance(entry, dict):
                for key in ("code", "link", "account", "credentials", "item"):
                    value = entry.get(key)
                    if isinstance(value, str) and value.strip():
                        codes.append(value.strip())
                        break
    if not codes:
        raise PurchaseUncertain("supplier returned no deliverable content")
    return codes[:20]


@transaction.atomic
def _claim(order_item) -> Fulfillment:
    """Lock the fulfilment row and take the lease, or refuse to proceed."""
    fulfillment, _ = Fulfillment.objects.select_for_update().get_or_create(
        order_item=order_item
    )
    if fulfillment.status == Fulfillment.Status.DELIVERED:
        raise PurchaseRefused("already delivered")
    if fulfillment.status == "purchasing":
        raise PurchaseUncertain("another attempt is in flight")
    fulfillment.status = "purchasing"
    fulfillment.save(update_fields=["status", "updated_at"])
    return fulfillment


@transaction.atomic
def _store(fulfillment, codes):
    EncryptedDelivery.objects.update_or_create(
        fulfillment=fulfillment, defaults={"ciphertext": crypto.encrypt_delivery(codes)}
    )
    fulfillment.status = Fulfillment.Status.DELIVERED
    fulfillment.save(update_fields=["status", "updated_at"])
    _maybe_fulfil(fulfillment.order_item.order_id)


def _maybe_fulfil(order_id):
    order = Order.objects.filter(pk=order_id).first()
    if not order:
        return
    items = list(order.items.all())
    delivered = Fulfillment.objects.filter(
        order_item__in=items, status=Fulfillment.Status.DELIVERED
    ).count()
    if delivered >= len(items):
        Order.objects.filter(pk=order.pk, status="paid").update(
            status="fulfilled", updated_at=timezone.now()
        )


@transaction.atomic
def _mark(order_item, status, note=None):
    Fulfillment.objects.update_or_create(
        order_item=order_item,
        defaults={"status": status},
    )
    logger.info("auto-delivery: item %s -> %s (%s)", order_item.pk, status, note or "")


def alert(message: str) -> None:
    """Tell a human. A delivery problem must never be silent."""
    logger.warning("auto-delivery alert: %s", message)
    token = getattr(settings, "TELEGRAM_OPS_BOT_TOKEN", "") or ""
    chat = getattr(settings, "TELEGRAM_OPS_CHAT_ID", "") or ""
    if not token or not chat:
        return
    try:
        import requests

        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": chat,
                "message_thread_id": getattr(settings, "TELEGRAM_OPS_TOPIC_ID", 0) or None,
                "text": message[:3500],
                "disable_web_page_preview": True,
            },
            timeout=(3.05, 8),
        )
    except Exception:  # noqa: BLE001 - an alert must never break delivery
        logger.exception("could not send the ops alert")


def deliver_paid_order(order) -> dict:
    """Best-effort automatic delivery for a paid order.

    Returns a small summary. Never raises: a delivery failure must not turn a
    successful payment into an error for the customer.
    """
    summary = {"delivered": 0, "refused": 0, "uncertain": 0}
    for item in order.items.all():
        if item.provider != "akunding":
            # Only Akunding has an order API wired here; AIX stays manual.
            continue
        try:
            supplier_row = SupplierProduct.objects.filter(
                provider="akunding", external_sku=str(item.external_sku)
            ).first()
            if supplier_row is None:
                raise PurchaseRefused("no supplier product for this SKU")
            if supplier_row.supplier_stock <= 0:
                raise PurchaseRefused("supplier reports no stock")
            product_id = int(str(item.external_sku))
            quantity = int(item.quantity or 1)

            balance = supplier_balance("akunding")
            cost = float(supplier_row.supplier_price) * quantity
            if balance < cost:
                alert(
                    "⚠️ موجودی Akunding کافی نیست\n"
                    f"سفارش: {order.pk}\nمحصول: {item.product_name[:60]}\n"
                    f"لازم: {cost:.2f} USDT · موجود: {balance:.2f} USDT\n"
                    "تحویل دستی لازم است."
                )
                raise PurchaseRefused("insufficient supplier balance")

            fulfillment = _claim(item)
            # Persist the key before the call so a retry can never double-buy.
            key = str(fulfillment.request_id)
        except PurchaseRefused as exc:
            summary["refused"] += 1
            _mark(item, "created", str(exc))
            continue
        except PurchaseUncertain as exc:
            summary["uncertain"] += 1
            _mark(item, "review", str(exc))
            continue

        try:
            status, data = _request(
                "POST",
                AKUNDING_ORDERS,
                provider="akunding",
                body={"product_id": product_id, "quantity": quantity},
                headers={"X-Idempotency-Key": key},
            )
            if status in (200, 201):
                codes = _extract_codes(data)
            elif status in (400, 402, 409, 422):
                raise PurchaseRefused(f"supplier refused (HTTP {status})")
            else:
                raise PurchaseUncertain(f"supplier answered HTTP {status}")
        except PurchaseRefused as exc:
            summary["refused"] += 1
            _mark(item, "review", str(exc))
            alert(
                f"⚠️ خرید خودکار رد شد\nسفارش: {order.pk}\n{item.product_name[:60]}\n{exc}"
            )
            continue
        except PurchaseUncertain as exc:
            summary["uncertain"] += 1
            _mark(item, "review", str(exc))
            alert(
                f"🔴 وضعیت خرید نامشخص است — دستی بررسی کنید\n"
                f"سفارش: {order.pk}\n{item.product_name[:60]}\n"
                f"request_id: {key}\n{exc}\n"
                "خودکار دوباره تلاش نمی‌شود."
            )
            continue

        try:
            _store(fulfillment, codes)
        except Exception as exc:  # noqa: BLE001
            summary["uncertain"] += 1
            _mark(item, "review", "could not store the delivery")
            alert(
                f"🔴 کد گرفته شد ولی ذخیره نشد\nسفارش: {order.pk}\n"
                f"request_id: {key}\n{exc}"
            )
            continue
        summary["delivered"] += 1

    return summary


__all__ = ["PurchaseRefused", "PurchaseUncertain", "alert", "deliver_paid_order"]
