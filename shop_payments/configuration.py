"""Fail-closed, opt-in settings. Existing billing settings are intentionally not reused."""

import ipaddress
import re
import uuid
from urllib.parse import urlsplit

from django.conf import settings


class GatewayNotConfigured(Exception):
    pass


def _setting(name):
    return getattr(settings, "SHOP_PAYMENTS_" + name, None)


def _credential(name, minimum):
    value = _setting(name)
    if not isinstance(value, str) or value != value.strip() or len(value) < minimum:
        raise GatewayNotConfigured
    lowered = value.lower()
    if any(
        word in lowered
        for word in ("example", "placeholder", "changeme", "change-me", "your-", "dummy")
    ):
        raise GatewayNotConfigured
    return value


def _callback(name):
    url = _setting(name)
    if not isinstance(url, str) or len(url) > 2048:
        raise GatewayNotConfigured
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        try:
            ipaddress.ip_address(host)
            raise GatewayNotConfigured
        except ValueError:
            pass
        if (
            parsed.scheme != "https"
            or not host
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or host in {"localhost", "example.com", "example.org", "example.net"}
            or host.endswith(
                (
                    ".localhost",
                    ".example",
                    ".invalid",
                    ".test",
                    ".example.com",
                    ".example.org",
                    ".example.net",
                )
            )
            or parsed.port not in (None, 443)
        ):
            raise GatewayNotConfigured
    except ValueError as exc:
        raise GatewayNotConfigured from exc
    return url


def zarinpal():
    if _setting("ZARINPAL_ENABLED") is not True:
        raise GatewayNotConfigured
    merchant_id = _credential("ZARINPAL_MERCHANT_ID", 36)
    try:
        uuid.UUID(merchant_id)
    except ValueError as exc:
        raise GatewayNotConfigured from exc
    return {
        "merchant_id": merchant_id,
        "callback_url": _callback("ZARINPAL_CALLBACK_URL"),
        "sandbox": _setting("ZARINPAL_SANDBOX") is True,
    }


def nowpayments():
    if _setting("NOWPAYMENTS_ENABLED") is not True:
        raise GatewayNotConfigured
    api_key = _credential("NOWPAYMENTS_API_KEY", 16)
    secret = _credential("NOWPAYMENTS_IPN_SECRET", 32)
    if secret == api_key:
        raise GatewayNotConfigured
    pay_currency = _setting("NOWPAYMENTS_PAY_CURRENCY")
    if not isinstance(pay_currency, str) or not re.fullmatch(r"[a-z0-9]{2,32}", pay_currency):
        raise GatewayNotConfigured
    return {
        "api_key": api_key,
        "ipn_secret": secret,
        "callback_url": _callback("NOWPAYMENTS_IPN_URL"),
        "pay_currency": pay_currency,
        "sandbox": _setting("NOWPAYMENTS_SANDBOX") is True,
    }


def packpay():
    """PackPay (Iranian bank IPG).

    Amounts are sent in **rials**: the shop stores IRT in toman and the caller
    multiplies by ten exactly once.
    """
    if _setting("PACKPAY_ENABLED") is not True:
        raise GatewayNotConfigured
    client_id = _credential("PACKPAY_CLIENT_ID", 8)
    client_secret = _credential("PACKPAY_CLIENT_SECRET", 16)
    refresh_token = _credential("PACKPAY_REFRESH_TOKEN", 8)
    if client_secret == refresh_token:
        raise GatewayNotConfigured
    callback_url = _callback("PACKPAY_CALLBACK_URL")
    return {
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
        "callback_url": callback_url,
        "sandbox": _setting("PACKPAY_SANDBOX") is True,
    }


def telegram_stars():
    """Telegram Stars.

    There is no merchant credential here: the *bot* creates the invoice with its
    own token, and the backend only needs to know that a bot is configured at all
    so it can refuse the method instead of offering something unusable.
    """
    token = getattr(settings, "TELEGRAM_SHOP_BOT_TOKEN", "") or ""
    if not isinstance(token, str):
        raise GatewayNotConfigured
    # A bot token is "<bot id>:<secret>"; anything else is a placeholder.
    if not re.fullmatch(r"[0-9]{5,}:[A-Za-z0-9_-]{30,}", token.strip()):
        raise GatewayNotConfigured
    service_token = getattr(settings, "SHOP_BOT_SERVICE_TOKEN", "") or ""
    if len(service_token) < 24:
        # Without it the bot cannot prove a payment to the backend at all.
        raise GatewayNotConfigured
    return {"service_token": service_token}
