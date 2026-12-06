"""Equivalent charging: one order value, several ways to pay it.

The catalog price is authoritative. A quote turns it into the amount the customer
will actually be charged through a given method, and freezes the rate used, so:

- the customer sees all the options at the same instant, at the same value,
- a rate move between quote and settlement cannot change what they owe,
- the gateway's own reported amount can be checked against something durable.

Rules that must not be relaxed:

1. Rates come from :mod:`shop_payments.fx` or settings, never from a request.
2. Amounts are rounded **up** in the customer's disfavour only where the smallest
   unit cannot represent the value (stars are whole, toman are whole).
3. A margin is applied so that gateway fees and conversion spread do not make a
   sale a loss.
4. An unsupported pair raises; it is never silently converted.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal
from typing import Final

from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from . import fx

logger = logging.getLogger(__name__)

QUOTE_TTL_SECONDS: Final = 900  # 15 minutes

IRT = "IRT"
USD = "USD"
XTR = "XTR"


class QuoteUnavailable(Exception):
    """The requested method cannot be quoted right now."""


@dataclass(frozen=True)
class Quote:
    method: str
    charge_amount: Decimal
    charge_currency: str
    rate: Decimal
    rate_note: str
    expires_at: object

    def as_dict(self) -> dict:
        return {
            "method": self.method,
            "charge_amount": str(self.charge_amount),
            "charge_currency": self.charge_currency,
            "rate": str(self.rate),
            "rate_note": self.rate_note,
            "expires_at": self.expires_at.isoformat()
            if hasattr(self.expires_at, "isoformat")
            else self.expires_at,
        }


def _decimal_setting(name, default):
    raw = getattr(settings, name, default)
    try:
        value = Decimal(str(raw))
    except Exception:  # noqa: BLE001 - a bad setting must not crash a request
        return Decimal(str(default))
    return value if value.is_finite() else Decimal(str(default))


def usd_irt_margin() -> Decimal:
    """Percent added on top of the market rate when quoting rial prices."""
    margin = _decimal_setting("SHOP_FX_USD_IRT_MARGIN_PERCENT", "2")
    return Decimal("1") + (margin / Decimal("100"))


def stars_per_usd() -> Decimal:
    """How many stars the shop charges per US dollar.

    Stars are bought by the customer inside Telegram at a markup and settle to us
    only after conversion, so this rate is a business decision, not a market one.
    ``SHOP_FX_STARS_PER_USD`` is the number of stars charged for one dollar.
    """
    value = _decimal_setting("SHOP_FX_STARS_PER_USD", "75")
    if value <= 0:
        raise QuoteUnavailable("SHOP_FX_STARS_PER_USD must be positive")
    return value


def _quantize(amount: Decimal, unit: Decimal) -> Decimal:
    return amount.quantize(unit, rounding=ROUND_CEILING)


def quote_irt(amount_usd: Decimal) -> Quote:
    """US-dollar value expressed in toman (IRT is whole toman)."""
    rate = fx.usd_irt_toman() * usd_irt_margin()
    toman = _quantize(amount_usd * rate, Decimal("1"))
    return Quote(
        method="",
        charge_amount=toman,
        charge_currency=IRT,
        rate=rate.quantize(Decimal("0.01")),
        rate_note="USD/IRT market rate plus margin",
        expires_at=timezone.now() + timezone.timedelta(seconds=QUOTE_TTL_SECONDS),
    )


def quote_stars(amount_usd: Decimal) -> Quote:
    """US-dollar value expressed in Telegram Stars (whole stars)."""
    rate = stars_per_usd()
    stars = _quantize(amount_usd * rate, Decimal("1"))
    if stars < 1:
        raise QuoteUnavailable("the amount is below one star")
    maximum = getattr(settings, "SHOP_FX_STARS_MAX_PER_INVOICE", 10000)
    try:
        maximum = int(maximum)
    except (TypeError, ValueError):
        maximum = 10000
    if stars > maximum:
        # A single Stars invoice is capped by Telegram.
        raise QuoteUnavailable(f"the amount exceeds {maximum} stars")
    return Quote(
        method="",
        charge_amount=stars,
        charge_currency=XTR,
        rate=rate.quantize(Decimal("0.0001")),
        rate_note="stars per US dollar (configured)",
        expires_at=timezone.now() + timezone.timedelta(seconds=QUOTE_TTL_SECONDS),
    )


def quote_usd(amount_usd: Decimal) -> Quote:
    """Identity: the order and the charge are the same USD amount."""
    return Quote(
        method="",
        charge_amount=amount_usd.quantize(Decimal("0.01"), rounding=ROUND_CEILING),
        charge_currency=USD,
        rate=Decimal("1"),
        rate_note="same currency",
        expires_at=timezone.now() + timezone.timedelta(seconds=QUOTE_TTL_SECONDS),
    )


# Which native charge currency each method uses, and whether the order currency
# can even be expressed in it.
METHOD_CHARGE_CURRENCY: Final = {
    "packpay": IRT,
    "zarinpal": IRT,
    "nowpayments": USD,
    "telegram_stars": XTR,
}


def quote_for_method(method: str, order_total: Decimal, order_currency: str) -> Quote:
    """Quote ``order_total`` in ``order_currency`` for ``method``.

    Only USD <-> IRT <-> XTR through the dollar are supported, and the rate that
    makes the conversion is frozen in the returned quote.
    """
    target = METHOD_CHARGE_CURRENCY.get(method)
    if target is None:
        raise QuoteUnavailable(f"unknown method {method!r}")

    try:
        total = Decimal(order_total)
    except Exception as exc:  # noqa: BLE001
        raise QuoteUnavailable("the order total is not a number") from exc
    if not total.is_finite() or total <= 0:
        raise QuoteUnavailable("the order total must be positive")

    # Normalise the order value to USD first.
    if order_currency == USD:
        usd = total
    elif order_currency == IRT:
        # No margin here: a toman price already carries the shop's margin, so
        # adding the FX margin again would shrink the value the customer gets.
        rate = fx.usd_irt_toman()
        if rate <= 0:
            raise QuoteUnavailable("invalid USD/IRT rate")
        usd = total / rate
    else:
        raise QuoteUnavailable(f"unsupported order currency {order_currency!r}")

    if target == USD:
        quoted = quote_usd(usd)
    elif target == IRT:
        quoted = quote_irt(usd)
    elif target == XTR:
        quoted = quote_stars(usd)
    else:  # pragma: no cover - guarded by the mapping above
        raise QuoteUnavailable(f"unsupported charge currency {target!r}")

    return Quote(
        method=method,
        charge_amount=quoted.charge_amount,
        charge_currency=quoted.charge_currency,
        rate=quoted.rate,
        rate_note=quoted.rate_note,
        expires_at=quoted.expires_at,
    )


def is_expired(raw) -> bool:
    """True when a stored quote timestamp is missing, unreadable or past."""
    if raw is None:
        return True
    if isinstance(raw, str):
        parsed = parse_datetime(raw)
    else:
        parsed = raw
    if parsed is None:
        return True
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.utc)
    return parsed <= timezone.now()


__all__ = [
    "IRT",
    "METHOD_CHARGE_CURRENCY",
    "QUOTE_TTL_SECONDS",
    "Quote",
    "QuoteUnavailable",
    "USD",
    "XTR",
    "is_expired",
    "quote_for_method",
    "stars_per_usd",
    "usd_irt_margin",
]
