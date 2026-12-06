"""Which ways can this order be paid, and what does each one cost right now?

One response gives a client everything it needs to render the choice: every
supported method, the equivalent amount in that method's currency, and why an
unavailable method is unavailable. No method disappears silently.
"""

from __future__ import annotations

from decimal import Decimal

from django.conf import settings

from . import configuration, quotes, registry


def _configured(provider_name: str) -> bool:
    try:
        registry.get(provider_name).config()
    except (configuration.GatewayNotConfigured, registry.UnknownGateway):
        return False
    return True


# Client-facing label and ordering. A method is only offered when both it and
# its gateway are available.
METHODS = (
    ("packpay", "payments.packpay", "پرداخت ریالی"),
    ("nowpayments", "payments.nowpayments", "پرداخت رمزارزی"),
    ("telegram_stars", "payments.telegram_stars", "پرداخت با استارز تلگرام"),
    ("zarinpal", "payments.zarinpal", "پرداخت با زرین‌پال"),
)


def _stars_available() -> bool:
    """Stars need a bot token; without one the method cannot be offered."""
    token = getattr(settings, "TELEGRAM_SHOP_BOT_TOKEN", "") or ""
    return bool(token) and not getattr(settings, "SHOP_PAYMENTS_STARS_DISABLED", False)


def available_methods(order) -> dict:
    """Build the method list for ``order``.

    Each entry says whether it is enabled and, if not, why. The amounts are all
    quotable at the same instant so the client can show one equivalent value.
    """
    methods = []
    total = Decimal(str(order.total_amount))

    for name, _key, label in METHODS:
        entry = {"method": name, "label": label, "enabled": False}
        if name == "telegram_stars":
            if not _stars_available():
                entry["reason"] = "not_configured"
                methods.append(entry)
                continue
        elif not _configured(name):
            entry["reason"] = "not_configured"
            methods.append(entry)
            continue

        try:
            quote = quotes.quote_for_method(name, total, order.currency)
        except quotes.QuoteUnavailable as exc:
            entry["reason"] = "unavailable"
            entry["detail"] = str(exc)
            methods.append(entry)
            continue

        entry.update(
            enabled=True,
            charge_amount=str(quote.charge_amount),
            charge_currency=quote.charge_currency,
            rate=str(quote.rate),
            rate_note=quote.rate_note,
            expires_at=quote.expires_at.isoformat()
            if hasattr(quote.expires_at, "isoformat")
            else None,
        )
        methods.append(entry)

    return {
        "order_id": str(order.pk),
        "total_amount": str(total),
        "currency": order.currency,
        "methods": methods,
    }


__all__ = ["METHODS", "available_methods"]
