"""Gateway registry.

Adding a payment provider must be *one entry*, not a new ``if provider == ...``
branch inside the payment state machine. This module is that entry point.

A provider is described by a :class:`GatewaySpec`:

- ``currencies`` — the order currencies this gateway can settle natively
- ``config``     — returns validated, fail-closed configuration (or raises
                   :class:`shop_payments.configuration.GatewayNotConfigured`)
- ``create``     — creates the payment at the provider, returns the fields to
                   persist on ``Payment``
- ``describe``   — what to show the client for a payment that is still pending
                   (a redirect URL, an address and amount, an invoice link, ...)

Everything else — locking, the state machine, reconciliation, the audit trail —
stays in ``services.py`` and is shared by every provider.

Security invariants that every gateway must keep:

1. Never trust a client for amount, currency or status.
2. An ambiguous provider outcome raises ``GatewayUncertain``; the payment moves
   to ``reconcile`` and is never retried automatically.
3. Never log a credential, a raw provider body or a provider exception.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from . import configuration, gateways
from .models import Payment


class UnknownGateway(Exception):
    """Raised when a provider or a currency has no registered gateway."""


@dataclass(frozen=True)
class GatewaySpec:
    """Everything the payment state machine needs to know about a provider."""

    name: str
    currencies: tuple[str, ...]
    config: Callable[[], dict]
    create: Callable[..., dict]
    describe: Callable[..., dict]


def _describe_zarinpal(payment: Payment, config: dict) -> dict:
    return {"payment_url": gateways.zarinpal_url(payment, config)}


def _describe_nowpayments(payment: Payment, config: dict) -> dict:
    # These columns are only ever written from the provider's create response.
    return {
        "pay_address": payment.pay_address,
        "pay_extra_id": payment.pay_extra_id,
        "pay_currency": payment.pay_currency,
        "pay_amount": payment.pay_amount,
    }


GATEWAYS: dict[str, GatewaySpec] = {
    Payment.Provider.ZARINPAL: GatewaySpec(
        name=Payment.Provider.ZARINPAL,
        currencies=("IRT",),
        config=configuration.zarinpal,
        create=gateways.create_zarinpal,
        describe=_describe_zarinpal,
    ),
    Payment.Provider.NOWPAYMENTS: GatewaySpec(
        name=Payment.Provider.NOWPAYMENTS,
        currencies=("USD",),
        config=configuration.nowpayments,
        create=gateways.create_nowpayments,
        describe=_describe_nowpayments,
    ),
}


def get(provider: str) -> GatewaySpec:
    """Return the spec for ``provider`` or raise :class:`UnknownGateway`."""
    try:
        return GATEWAYS[provider]
    except KeyError:
        raise UnknownGateway(f"No gateway registered for {provider!r}.") from None


def provider_for_currency(currency: str) -> str:
    """The provider that settles ``currency`` natively.

    Deliberately does not guess: an unsupported currency is an error, not a
    silent conversion. Cross-currency charging belongs to the quote layer.
    """
    for spec in GATEWAYS.values():
        if currency in spec.currencies:
            return spec.name
    raise UnknownGateway(f"No gateway registered for currency {currency!r}.")


def providers() -> tuple[str, ...]:
    return tuple(GATEWAYS)


__all__ = [
    "GATEWAYS",
    "GatewaySpec",
    "UnknownGateway",
    "get",
    "provider_for_currency",
    "providers",
]
