"""Automatic delivery: buy from the supplier the moment an order is paid.

Two suppliers, two documented contracts, one rule set. This spends real money,
so every guard here exists to make a double purchase impossible and a silent
failure impossible.

Akunding — https://akunding.shop/api/docs
    POST /v1/orders
        Authorization: Bearer ak_...
        X-Idempotency-Key: <required>
        {"product_id": 103, "quantity": 1}
    ->  200 {"id": 2, "status": "delivered", "items": ["CODE"], "charged": 0.30}
    `status: "paid"` with empty `items` means the purchase succeeded and the codes
    are still being produced: poll `/v1/orders/{id}`. Never buy again.
    402 = balance too low. The same idempotency key is safe to reuse.

AIX — https://aixstorex.com/account/api/docs
    POST /order
        Authorization: Bearer aix_live_...
        {"request_id": "<uuid>", "product_id": "...", "quantity": 1, "max_total": "5.00"}
    ->  201 new, 200 replay of the same request_id
    409 PRICE_CHANGED / 409 OUT_OF_STOCK / 402 INSUFFICIENT_BALANCE never charge.
    A timeout does NOT mean failure: recover with GET /order?request_id=...

Rules that must not be relaxed:

1. **Exactly one purchase per item.** The key (and for AIX the request_id) is
   persisted before the external call and reused afterwards.
2. **Never retry an unknown outcome by itself.** It goes to ``review`` and a human
   is alerted.
3. **The price guard is ours, never the customer's.** AIX ``max_total`` is derived
   from the supplier snapshot plus a margin, so a price jump cannot drain the
   wallet.
4. **Balance and stock are checked first.** A purchase that cannot be afforded is
   not attempted.
"""

from __future__ import annotations

import json
import logging
import ssl
import time

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from shop.models import Order

from . import crypto
from .models import EncryptedDelivery, Fulfillment, SupplierProduct

logger = logging.getLogger(__name__)

AKUNDING_API = "https://akunding.shop/api"
AIX_API = "https://api.aixstorex.com/api"

CONNECT_TIMEOUT = 3.0
READ_TIMEOUT = 20.0
MAX_BODY = 262144
POLL_ATTEMPTS = 6
POLL_DELAY = 3.0
# AIX needs a ceiling. 15% above the snapshot absorbs small moves but stops a
# price jump from emptying the wallet.
AIX_MAX_TOTAL_MARGIN = 1.15


class PurchaseRefused(Exception):
    """The supplier said no in a way that proves nothing was purchased."""


class PurchaseUncertain(Exception):
    """The outcome is unknown: may have been bought. Never retry automatically."""


class PurchasePending(Exception):
    """Paid, codes not produced yet. Poll; never buy again."""


def _credential(provider: str) -> str:
    if provider == "akunding":
        key = getattr(settings, "SHOP_SUPPLIERS_AKUNDING_API_KEY", "") or ""
    elif provider == "aix":
        key = getattr(settings, "SHOP_SUPPLIERS_AIX_API_KEY", "") or ""
    else:
        key = ""
    if len(key) < 16:
        raise PurchaseRefused("no supplier credential is configured")
    return key


def _request(provider: str, method: str, url: str, *, body=None, headers=None):
    """One signed supplier call. Returns (status, parsed body)."""
    import urllib3

    request_headers = {
        "Authorization": "Bearer " + _credential(provider),
        "Accept": "application/json",
        "User-Agent": "gcat-shop/1.0",
    }
    if headers:
        request_headers.update(headers)
    payload = None
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        request_headers["Content-Type"] = "application/json"

    pool = urllib3.PoolManager(
        ssl_context=ssl.create_default_context(), retries=False
    )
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
        status = response.status
        raw = response.read(MAX_BODY + 1)
        response.release_conn()
    except (urllib3.exceptions.HTTPError, OSError):
        raise PurchaseUncertain("supplier request failed") from None

    if len(raw) > MAX_BODY:
        raise PurchaseUncertain("supplier response too large")
    try:
        data = json.loads(raw.decode("utf-8")) if raw else None
    except (UnicodeDecodeError, ValueError):
        raise PurchaseUncertain("supplier response unreadable") from None
    return status, data


# --- balances ----------------------------------------------------------------
def supplier_balance(provider: str) -> float:
    if provider == "akunding":
        status, data = _request("akunding", "GET", AKUNDING_API + "/v1/me")
    elif provider == "aix":
        status, data = _request("aix", "GET", AIX_API + "/balance")
    else:
        raise PurchaseRefused("unknown supplier")
    if status != 200 or not isinstance(data, dict):
        raise PurchaseUncertain("could not read the supplier balance")
    try:
        return float(data.get("balance"))
    except (TypeError, ValueError):
        raise PurchaseUncertain("supplier balance unreadable") from None


# --- delivery extraction -----------------------------------------------------
def _akunding_codes(data) -> list[str]:
    if not isinstance(data, dict):
        raise PurchaseUncertain("unexpected supplier payload")
    items = data.get("items")
    codes = [i.strip() for i in items if isinstance(i, str) and i.strip()] if isinstance(
        items, list
    ) else []
    if not codes:
        if str(data.get("status") or "").lower() in ("paid", "pending", "processing"):
            raise PurchasePending("codes are still being produced")
        raise PurchaseUncertain("supplier returned no items")
    return codes[:20]


def _aix_codes(data) -> list[str]:
    """AIX returns the delivered items in the order object; accept the documented
    shapes and refuse anything else rather than storing a guess."""
    if not isinstance(data, dict):
        raise PurchaseUncertain("unexpected supplier payload")
    order = data.get("order") if isinstance(data.get("order"), dict) else data
    for key in ("items", "deliveries", "codes"):
        items = order.get(key)
        if isinstance(items, list):
            codes = []
            for entry in items:
                if isinstance(entry, str) and entry.strip():
                    codes.append(entry.strip())
                elif isinstance(entry, dict):
                    for field in ("code", "content", "item", "value"):
                        value = entry.get(field)
                        if isinstance(value, str) and value.strip():
                            codes.append(value.strip())
                            break
            if codes:
                return codes[:20]
    if str(order.get("status") or "").lower() in ("pending", "paid", "processing", "in_progress"):
        raise PurchasePending("codes are still being produced")
    raise PurchaseUncertain("supplier returned no items")


# --- purchases ---------------------------------------------------------------
def _buy_akunding(item, supplier_row, key: str) -> list[str]:
    quantity = int(item.quantity or 1)
    try:
        product_id = int(str(item.external_sku))
    except (TypeError, ValueError):
        raise PurchaseRefused("supplier product id is not numeric") from None

    status, data = _request(
        "akunding",
        "POST",
        AKUNDING_API + "/v1/orders",
        body={"product_id": product_id, "quantity": quantity},
        headers={"X-Idempotency-Key": key},
    )
    if status == 402:
        raise PurchaseRefused("insufficient supplier balance")
    if status in (400, 404, 409, 422):
        raise PurchaseRefused(f"supplier refused (HTTP {status})")
    if status not in (200, 201):
        raise PurchaseUncertain(f"supplier answered HTTP {status}")

    try:
        return _akunding_codes(data)
    except PurchasePending:
        order_id = data.get("id") if isinstance(data, dict) else None
        if order_id is None:
            raise PurchasePending("no order id to poll") from None
        for _attempt in range(POLL_ATTEMPTS):
            time.sleep(POLL_DELAY)
            p_status, p_data = _request(
                "akunding", "GET", f"{AKUNDING_API}/v1/orders/{order_id}"
            )
            if p_status != 200:
                raise PurchaseUncertain(f"polling answered HTTP {p_status}") from None
            try:
                return _akunding_codes(p_data)
            except PurchasePending:
                continue
        raise PurchasePending("supplier is still producing the codes") from None


def _buy_aix(item, supplier_row, key: str) -> list[str]:
    quantity = int(item.quantity or 1)
    product_id = str(item.external_sku)
    snapshot = float(supplier_row.supplier_price) * quantity
    max_total = round(snapshot * AIX_MAX_TOTAL_MARGIN, 2)

    status, data = _request(
        "aix",
        "POST",
        AIX_API + "/order",
        body={
            "request_id": key,
            "product_id": product_id,
            "quantity": quantity,
            "max_total": f"{max_total:.2f}",
        },
    )
    if status == 402:
        raise PurchaseRefused("insufficient supplier balance")
    if status == 409:
        code = str((data or {}).get("error", {}).get("code", "")) if isinstance(
            data, dict
        ) else ""
        if code in ("PRICE_CHANGED", "OUT_OF_STOCK", "INSUFFICIENT_BALANCE"):
            raise PurchaseRefused(f"supplier refused: {code}")
        if code == "REQUEST_ID_CONFLICT":
            # The key was reused with different arguments: a bug, not a retry.
            raise PurchaseUncertain("request id conflict")
        raise PurchaseRefused("supplier refused (409)")
    if status not in (200, 201):
        # 429/503 and anything else: the order may exist. Recover, never re-buy.
        raise PurchaseUncertain(f"supplier answered HTTP {status}")

    return _aix_codes(data)


def _recover_aix(key: str) -> list[str]:
    """After a timeout the order may exist. Look it up by request_id."""
    status, data = _request("aix", "GET", f"{AIX_API}/order?request_id={key}")
    if status == 200:
        return _aix_codes(data)
    raise PurchaseUncertain("could not recover the order")


# --- persistence -------------------------------------------------------------
@transaction.atomic
def _claim(order_item) -> Fulfillment:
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
def _mark(order_item, status, note=""):
    Fulfillment.objects.update_or_create(order_item=order_item, defaults={"status": status})
    logger.info("auto-delivery: item %s -> %s (%s)", order_item.pk, status, note[:120])


def alert(message: str) -> None:
    """A delivery problem must never be silent."""
    logger.warning("auto-delivery: %s", message)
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
    """Best-effort automatic delivery for a paid order. Never raises."""
    summary = {"delivered": 0, "refused": 0, "uncertain": 0, "pending": 0}

    for item in order.items.all():
        provider = item.provider
        if provider not in ("akunding", "aix"):
            continue  # manual products stay manual

        supplier_row = SupplierProduct.objects.filter(
            provider=provider, external_sku=str(item.external_sku)
        ).first()
        try:
            if supplier_row is None:
                raise PurchaseRefused("no supplier product for this SKU")
            if supplier_row.supplier_stock <= 0:
                raise PurchaseRefused("supplier reports no stock")

            cost = float(supplier_row.supplier_price) * int(item.quantity or 1)
            balance = supplier_balance(provider)
            if balance < cost:
                alert(
                    f"⚠️ موجودی {provider} کافی نیست\nسفارش: {order.pk}\n"
                    f"{item.product_name[:60]}\nلازم: {cost:.2f} · موجود: {balance:.2f} USDT"
                )
                raise PurchaseRefused("insufficient supplier balance")

            fulfillment = _claim(item)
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
            if provider == "akunding":
                codes = _buy_akunding(item, supplier_row, key)
            else:
                try:
                    codes = _buy_aix(item, supplier_row, key)
                except PurchaseUncertain:
                    # A timeout may still have bought it: look it up, never re-buy.
                    codes = _recover_aix(key)
        except PurchaseRefused as exc:
            summary["refused"] += 1
            _mark(item, "review", str(exc))
            alert(
                f"⚠️ خرید خودکار رد شد\nسفارش: {order.pk}\n{item.product_name[:60]}\n{exc}"
            )
            continue
        except PurchasePending as exc:
            summary["pending"] += 1
            _mark(item, "purchasing", str(exc))
            alert(
                f"🟡 خرید انجام شد ولی کد آماده نیست\nسفارش: {order.pk}\n"
                f"{item.product_name[:60]}\nrequest: {key}\n{exc}\n"
                "دستی بررسی کنید — خودکار دوباره خرید نمی‌شود."
            )
            continue
        except PurchaseUncertain as exc:
            summary["uncertain"] += 1
            _mark(item, "review", str(exc))
            alert(
                f"🔴 وضعیت خرید نامشخص — دستی بررسی کنید\nسفارش: {order.pk}\n"
                f"{item.product_name[:60]}\nrequest: {key}\n{exc}"
            )
            continue

        try:
            _store(fulfillment, codes)
        except Exception as exc:  # noqa: BLE001
            summary["uncertain"] += 1
            _mark(item, "review", "could not store the delivery")
            alert(
                f"🔴 کد گرفته شد ولی ذخیره نشد\nسفارش: {order.pk}\n"
                f"request: {key}\n{exc}"
            )
            continue

        summary["delivered"] += 1

    return summary


__all__ = [
    "PurchasePending",
    "PurchaseRefused",
    "PurchaseUncertain",
    "alert",
    "deliver_paid_order",
    "supplier_balance",
]

