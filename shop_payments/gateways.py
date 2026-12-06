"""Provider HTTP calls only. No raw payloads, headers or exceptions are logged."""

import hashlib
import re
from decimal import Decimal, InvalidOperation

import requests
from django.views.decorators.debug import sensitive_variables


class GatewayUncertain(Exception):
    """The provider may have processed the call; never automatically create another."""


class GatewayRejected(Exception):
    """The provider definitively refused the request: no money moved.

    Only raise this when the provider's own answer proves nothing happened, for
    example an explicit "purchase failed" code. Anything ambiguous is
    :class:`GatewayUncertain`.
    """


def charge_of(payment):
    """What the customer is actually charged, with its currency.

    An order can be priced in one currency and paid in another (a USD order paid
    in rial through PackPay, or in Telegram Stars). When a quote was frozen on
    the payment it wins; otherwise the order value is the charge.

    Every gateway must charge *this*, never ``payment.amount`` directly:
    ``amount`` stays the authoritative order value for the settlement check.
    """
    amount = payment.charge_amount if payment.charge_amount is not None else payment.amount
    currency = payment.charge_currency or payment.currency
    return amount, currency


def _decimal(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ValueError("invalid amount")
    text = str(value)
    if len(text) > 64:
        raise ValueError("invalid amount")
    try:
        amount = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError("invalid amount") from exc
    if not amount.is_finite() or amount < 0 or abs(amount.adjusted()) > 60:
        raise ValueError("invalid amount")
    return amount


@sensitive_variables("kwargs", "response", "body")
def _http(method, url, **kwargs):
    try:
        response = method(url, timeout=(3.05, 8), verify=True, allow_redirects=False, **kwargs)
        response.raise_for_status()
        body = response.json()
        if not isinstance(body, dict):
            raise ValueError("unexpected response")
        return body
    except (requests.RequestException, ValueError, TypeError) as exc:
        raise GatewayUncertain from exc


def _zarin_base(config):
    return "https://sandbox.zarinpal.com" if config["sandbox"] else "https://payment.zarinpal.com"


def _now_base(config):
    return (
        "https://api-sandbox.nowpayments.io/v1"
        if config["sandbox"]
        else "https://api.nowpayments.io/v1"
    )


@sensitive_variables("config")
def create_zarinpal(payment, config):
    # Use IRR throughout to avoid inconsistent documented verify units for IRT.
    charge_amount, charge_currency = charge_of(payment)
    if charge_currency != "IRT":
        raise GatewayUncertain
    data = _http(
        requests.post,
        _zarin_base(config) + "/pg/v4/payment/request.json",
        json={
            "merchant_id": config["merchant_id"],
            "amount": int(charge_amount * 10),
            "currency": "IRR",
            "callback_url": config["callback_url"],
            "description": f"Order {payment.order_id}",
            "metadata": {"order_id": str(payment.order_id)},
        },
    )
    data = data.get("data")
    if not isinstance(data, dict) or data.get("code") != 100:
        raise GatewayUncertain
    authority = data.get("authority")
    prefix = "S" if config["sandbox"] else "A"
    if not isinstance(authority, str) or not re.fullmatch(prefix + r"[A-Za-z0-9]{35}", authority):
        raise GatewayUncertain
    return {"provider_payment_id": authority}


@sensitive_variables("config")
def verify_zarinpal(payment, config):
    charge_amount, charge_currency = charge_of(payment)
    if charge_currency != "IRT":
        raise GatewayUncertain
    body = _http(
        requests.post,
        _zarin_base(config) + "/pg/v4/payment/verify.json",
        json={
            "merchant_id": config["merchant_id"],
            "authority": payment.provider_payment_id,
            "amount": int(charge_amount * 10),
        },
    )
    data = body.get("data")
    if not isinstance(data, dict) or data.get("code") not in (100, 101):
        raise GatewayUncertain
    ref = data.get("ref_id")
    if (
        isinstance(ref, bool)
        or not isinstance(ref, (int, str))
        or not re.fullmatch(r"[0-9]{1,128}", str(ref))
    ):
        raise GatewayUncertain
    return str(ref)


@sensitive_variables("config")
def create_nowpayments(payment, config):
    charge_amount, charge_currency = charge_of(payment)
    if charge_currency != "USD":
        raise GatewayUncertain
    data = _http(
        requests.post,
        _now_base(config) + "/payment",
        headers={"x-api-key": config["api_key"]},
        json={
            "price_amount": str(charge_amount),
            "price_currency": "usd",
            "pay_currency": config["pay_currency"],
            "order_id": str(payment.order_id),
            "order_description": f"Order {payment.order_id}",
            "ipn_callback_url": config["callback_url"],
        },
    )
    try:
        payment_id = data.get("payment_id")
        if isinstance(payment_id, bool) or not re.fullmatch(r"[0-9]{1,128}", str(payment_id)):
            raise ValueError
        pay_amount = _decimal(data.get("pay_amount"))
        pay_currency = data.get("pay_currency")
        address = data.get("pay_address")
        extra_id = data.get("payin_extra_id") or ""
        if (
            str(data.get("order_id")) != str(payment.order_id)
            or data.get("price_currency") != "usd"
            or _decimal(data.get("price_amount")) != charge_amount
            or pay_currency != config["pay_currency"]
            or pay_amount <= 0
            or not isinstance(address, str)
            or not address
            or len(address) > 256
            or not isinstance(extra_id, str)
            or len(extra_id) > 256
        ):
            raise ValueError
    except (TypeError, ValueError):
        raise GatewayUncertain from None
    return {
        "provider_payment_id": str(payment_id),
        "pay_currency": pay_currency,
        "pay_amount": str(pay_amount),
        "pay_address": address,
        "pay_extra_id": extra_id,
    }


@sensitive_variables("config")
def get_nowpayments(payment, config):
    return _http(
        requests.get,
        _now_base(config) + "/payment/" + payment.provider_payment_id,
        headers={"x-api-key": config["api_key"]},
    )


def zarinpal_url(payment, config):
    return _zarin_base(config) + "/pg/StartPay/" + payment.provider_payment_id


# --- PackPay -----------------------------------------------------------------
# Iranian bank IPG. OAuth2 refresh-token flow, then a purchase that returns a
# reference code, then a redirect to the bank, then verify.
#
# Amounts are RIALS: the shop stores IRT in toman and the caller multiplies by
# ten exactly once.

PACKPAY_HOST = "https://dashboard.packpay.ir"


def _pack_base(config):
    return PACKPAY_HOST


def _packpay_token(config):
    """Access token for PackPay, cached until shortly before it expires.

    The provider returns the same refresh token it was given. If that ever
    changes, the stored one is stale: fail closed and make the operator update
    it, rather than silently breaking every payment later.
    """
    from django.core.cache import cache

    identity = hashlib.sha256(
        (config["client_id"] + "\x00" + config["refresh_token"]).encode()
    ).hexdigest()[:24]
    cache_key = "shop_payments:packpay:token:" + identity
    cached = cache.get(cache_key)
    if isinstance(cached, str) and cached:
        return cached

    url = _pack_base(config) + "/oauth/token"
    try:
        response = requests.post(
            url,
            params={"grant_type": "refresh_token", "refresh_token": config["refresh_token"]},
            auth=(config["client_id"], config["client_secret"]),
            timeout=(3.05, 8),
            verify=True,
            allow_redirects=False,
        )
        if response.status_code != 200:
            raise GatewayUncertain
        body = response.json()
    except (requests.RequestException, ValueError):
        raise GatewayUncertain from None
    if not isinstance(body, dict):
        raise GatewayUncertain
    token = body.get("access_token")
    expires_in = body.get("expires_in")
    if not isinstance(token, str) or not token or len(token) > 512:
        raise GatewayUncertain
    if body.get("refresh_token") not in (None, config["refresh_token"]):
        # A rotated refresh token would silently invalidate the configured one.
        raise GatewayUncertain
    try:
        lifetime = max(60, int(expires_in) - 120)
    except (TypeError, ValueError):
        lifetime = 300
    cache.set(cache_key, token, lifetime)
    return token


@sensitive_variables("config")
def _packpay_call(method, path, config, *, token, **kwargs):
    """One PackPay request. Returns (http_status, parsed_body)."""
    headers = {"accept": "application/json"}
    if token:
        headers["authorization"] = "Bearer " + token
    try:
        response = method(
            _pack_base(config) + path,
            headers=headers,
            timeout=(3.05, 8),
            verify=True,
            allow_redirects=False,
            **kwargs,
        )
    except requests.RequestException:
        raise GatewayUncertain from None
    if response.status_code in (401, 403):
        # Token trouble: an operator must look, never a silent retry.
        raise GatewayUncertain
    try:
        body = response.json()
    except ValueError:
        raise GatewayUncertain from None
    if not isinstance(body, dict):
        raise GatewayUncertain
    return response.status_code, body


@sensitive_variables("config")
def create_packpay(payment, config):
    charge_amount, charge_currency = charge_of(payment)
    if charge_currency != "IRT":
        raise GatewayUncertain
    rials = int(charge_amount) * 10
    if rials <= 0:
        raise GatewayUncertain
    token = _packpay_token(config)
    status_code, body = _packpay_call(
        requests.post,
        "/developers/bank/api/v2/purchase",
        config,
        token=token,
        params={
            "amount": rials,
            "callback_url": config["callback_url"],
        },
    )
    reference = body.get("reference_code")
    if (
        status_code != 200
        or str(body.get("status")) != "0"
        or isinstance(reference, bool)
        or not isinstance(reference, (str, int))
        or not re.fullmatch(r"[0-9]{1,32}", str(reference))
    ):
        raise GatewayUncertain
    return {"provider_payment_id": str(reference)}


def packpay_url(payment, config):
    return _pack_base(config) + "/bank/purchase/send?RefId=" + payment.provider_payment_id


def _packpay_amount_matches(body, expected_rials):
    """Cross-check an amount if the provider includes one. Unknown field -> True.

    The success payload has not been observed, so only fields that are present
    and numeric are compared; a mismatch is a hard failure, never a guess.
    """
    for field in ("amount", "price", "total", "total_amount"):
        value = body.get(field)
        if value is None:
            continue
        try:
            if int(Decimal(str(value))) != expected_rials:
                return False
        except (InvalidOperation, ValueError, TypeError):
            return False
    return True


@sensitive_variables("config")
def verify_packpay(payment, config):
    """Confirm the purchase. Returns the provider reference.

    Raises :class:`GatewayRejected` when the provider explicitly says the
    purchase did not succeed (money did not move), and
    :class:`GatewayUncertain` for anything else.
    """
    if payment.currency != "IRT":
        raise GatewayUncertain
    charge_amount, charge_currency = charge_of(payment)
    expected_rials = int(charge_amount) * 10
    token = _packpay_token(config)
    status_code, body = _packpay_call(
        requests.post,
        "/developers/bank/api/v2/purchase/verify",
        config,
        token=token,
        params={"reference_code": payment.provider_payment_id},
    )
    code = str(body.get("status", ""))
    if status_code == 200 and code == "0":
        if not _packpay_amount_matches(body, expected_rials):
            raise GatewayUncertain
        reference = body.get("ref_id") or body.get("reference_code") or payment.provider_payment_id
        reference = str(reference)
        if not re.fullmatch(r"[0-9A-Za-z]{1,128}", reference):
            raise GatewayUncertain
        return reference
    if code.startswith("SVC") or code in {"400", "404"}:
        # e.g. {"status":"SVC110","message":"خرید ناموفق بود"}
        raise GatewayRejected(body.get("message") or "purchase failed")
    raise GatewayUncertain


@sensitive_variables("config")
def report_packpay(payment, config):
    """Read-only purchase report, used only as a cross-check.

    A missing reference also answers ``status: 0`` with no transaction data, so
    this is never proof of payment on its own.
    """
    charge_amount, charge_currency = charge_of(payment)
    if charge_currency != "IRT":
        raise GatewayUncertain
    token = _packpay_token(config)
    status_code, body = _packpay_call(
        requests.get,
        "/developers/bank/api/v2/purchase",
        config,
        token=token,
        params={"reference_code": payment.provider_payment_id},
    )
    if status_code != 200 or str(body.get("status")) != "0":
        raise GatewayUncertain
    if not _packpay_amount_matches(body, int(charge_amount) * 10):
        raise GatewayUncertain
    return body

