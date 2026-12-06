"""Foreign-exchange rates for equivalent charging.

The catalog prices in USD or IRT. To charge the *same value* through a gateway
that settles in another currency we need a rate, and that rate must be a stored
snapshot — never something the client sends, and never something recomputed
between the quote and the settlement.

Source: TGJU's public rate feed. It is a third party: treat every number as
untrusted input and refuse anything implausible instead of charging nonsense.
"""

from __future__ import annotations

import logging
from decimal import Decimal, InvalidOperation

import requests
from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

TGJU_URL = "https://call1.tgju.org/ajax.json"
# TGJU quotes the free-market dollar in RIAL under this key.
TGJU_DOLLAR_KEY = "price_dollar_rl"

CACHE_KEY = "shop_payments:fx:usd_irt_toman"
CACHE_SECONDS = 900  # 15 minutes; the rate is a business input, not a tick

# A toman/USD value outside this band is a parse error or a broken feed, not a
# market move. Refusing is safer than charging a wrong amount.
MIN_PLAUSIBLE = Decimal("10000")
MAX_PLAUSIBLE = Decimal("100000000")


class RateUnavailable(Exception):
    """No trustworthy rate is available right now."""


def _parse_amount(raw) -> Decimal:
    if isinstance(raw, bool):
        raise ValueError("boolean amount")
    if isinstance(raw, (int, float)):
        text = str(raw)
    elif isinstance(raw, str):
        text = raw.replace(",", "").replace("٬", "").replace(" ", "").strip()
    else:
        raise ValueError("unexpected amount type")
    if not text or len(text) > 32:
        raise ValueError("bad amount")
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError("bad amount") from exc
    if not value.is_finite():
        raise ValueError("non-finite amount")
    return value


def fetch_usd_irt_toman() -> Decimal:
    """Fetch USD in toman from TGJU. Raises :class:`RateUnavailable`."""
    try:
        response = requests.get(
            TGJU_URL,
            timeout=(3.05, 8),
            verify=True,
            allow_redirects=False,
            headers={"User-Agent": "gcat-shop/1.0"},
        )
        if response.status_code != 200:
            raise RateUnavailable("rate source returned HTTP %s" % response.status_code)
        body = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise RateUnavailable("rate source unreachable") from exc

    current = body.get("current") if isinstance(body, dict) else None
    entry = current.get(TGJU_DOLLAR_KEY) if isinstance(current, dict) else None
    raw = entry.get("p") if isinstance(entry, dict) else None
    try:
        rials = _parse_amount(raw)
    except ValueError as exc:
        raise RateUnavailable("rate source returned an unreadable amount") from exc

    toman = rials / Decimal("10")
    if not (MIN_PLAUSIBLE <= toman <= MAX_PLAUSIBLE):
        raise RateUnavailable(f"implausible USD/IRT rate: {toman}")
    return toman.quantize(Decimal("1"))


def usd_irt_toman(*, allow_cache: bool = True) -> Decimal:
    """USD in toman, preferring an operator-set value over the live feed.

    Order of preference:
      1. ``SHOP_FX_USD_IRT_TOMAN`` when set — an explicit business decision wins.
      2. A cached live rate.
      3. A fresh live rate.
      4. The last value this process successfully fetched, even if stale, so a
         temporary feed outage does not take the shop down.
    """
    override = getattr(settings, "SHOP_FX_USD_IRT_TOMAN", None)
    if override:
        try:
            value = _parse_amount(override)
        except ValueError:
            value = None
        if value is not None and MIN_PLAUSIBLE <= value <= MAX_PLAUSIBLE:
            return value

    if allow_cache:
        cached = cache.get(CACHE_KEY)
        if isinstance(cached, str):
            try:
                return Decimal(cached)
            except InvalidOperation:
                pass

    try:
        value = fetch_usd_irt_toman()
    except RateUnavailable:
        stale = cache.get(CACHE_KEY + ":last")
        if isinstance(stale, str):
            try:
                logger.warning("fx: using the last known rate after a fetch failure")
                return Decimal(stale)
            except InvalidOperation:
                pass
        raise

    cache.set(CACHE_KEY, str(value), CACHE_SECONDS)
    cache.set(CACHE_KEY + ":last", str(value), 7 * 24 * 3600)
    return value


__all__ = [
    "CACHE_KEY",
    "RateUnavailable",
    "fetch_usd_irt_toman",
    "usd_irt_toman",
]
