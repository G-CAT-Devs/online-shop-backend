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


class NoGatewayConfigured(Exception):
    """A gateway exists for this currency, but none of them is configured."""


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


def _describe_packpay(payment: Payment, config: dict) -> dict:
    return {"payment_url": gateways.packpay_url(payment, config)}


def _create_stars(payment: Payment, config: dict) -> dict:
    """Stars needs no provider call here.

    The *bot* creates the invoice with its own token and Telegram sends
    ``pre_checkout_query`` / ``successful_payment`` to the bot, which then calls
    the confirm endpoint. The backend's job at initiation is only to reserve the
    order and freeze the star amount, which the quote already did.
    """
    return {}


def _describe_stars(payment: Payment, config: dict) -> dict:
    # charge_amount is stored with 4 decimals; a Stars invoice needs a whole
    # number, so normalise it here rather than making every client do it.
    amount = payment.charge_amount
    integral = str(int(amount)) if amount is not None else ""
    return {
        "invoice_required": True,
        "charge_amount": integral,
        "charge_currency": payment.charge_currency,
    }


GATEWAYS: dict[str, GatewaySpec] = {
    Payment.Provider.ZARINPAL: GatewaySpec(
        name=Payment.Provider.ZARINPAL,
        currencies=("IRT",),
        config=configuration.zarinpal,
        create=gateways.create_zarinpal,
        describe=_describe_zarinpal,
    ),
    Payment.Provider.PACKPAY: GatewaySpec(
        name=Payment.Provider.PACKPAY,
        currencies=("IRT",),
        config=configuration.packpay,
        create=gateways.create_packpay,
        describe=_describe_packpay,
    ),
    Payment.Provider.NOWPAYMENTS: GatewaySpec(
        name=Payment.Provider.NOWPAYMENTS,
        currencies=("USD",),
        config=configuration.nowpayments,
        create=gateways.create_nowpayments,
        describe=_describe_nowpayments,
    ),
    Payment.Provider.TELEGRAM_STARS: GatewaySpec(
        name=Payment.Provider.TELEGRAM_STARS,
        # Never routed automatically: Stars is only used when the customer picks
        # it, because the invoice has to be created by the bot.
        currencies=(),
        config=configuration.telegram_stars,
        create=_create_stars,
        describe=_describe_stars,
    ),
}


def get(provider: str) -> GatewaySpec:
    """Return the spec for ``provider`` or raise :class:`UnknownGateway`."""
    try:
        return GATEWAYS[provider]
    except KeyError:
        raise UnknownGateway(f"No gateway registered for {provider!r}.") from None


def provider_for_currency(currency: str) -> str:
    """The first *configured* provider that settles ``currency`` natively.

    Deliberately does not guess or convert: an unsupported currency is an error,
    not a silent exchange. Cross-currency charging belongs to the quote layer.

    Registry order is the preference order while the client cannot choose yet
    (ZarinPal, PackPay, NOWPayments). Once the methods endpoint exists, the
    client picks explicitly and this becomes the default only.

    Raises :class:`NoGatewayConfigured` when the currency is supported but no
    gateway for it is configured, and :class:`UnknownGateway` when no gateway
    can settle the currency at all.
    """
    supported = False
    for spec in GATEWAYS.values():
        if currency not in spec.currencies:
            continue
        supported = True
        try:
            spec.config()
        except configuration.GatewayNotConfigured:
            continue
        return spec.name
    if supported:
        raise NoGatewayConfigured(f"No gateway is configured for currency {currency!r}.")
    raise UnknownGateway(f"No gateway can settle currency {currency!r}.")


def providers() -> tuple[str, ...]:
    return tuple(GATEWAYS)


__all__ = [
    "GATEWAYS",
    "GatewaySpec",
    "NoGatewayConfigured",
    "UnknownGateway",
    "get",
    "provider_for_currency",
    "providers",
]
