"""Provider HTTP calls only. No raw payloads, headers or exceptions are logged."""

import re
from decimal import Decimal, InvalidOperation

import requests
from django.views.decorators.debug import sensitive_variables


class GatewayUncertain(Exception):
    """The provider may have processed the call; never automatically create another."""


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
    data = _http(
        requests.post,
        _zarin_base(config) + "/pg/v4/payment/request.json",
        json={
            "merchant_id": config["merchant_id"],
            "amount": int(payment.amount * 10),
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
    body = _http(
        requests.post,
        _zarin_base(config) + "/pg/v4/payment/verify.json",
        json={
            "merchant_id": config["merchant_id"],
            "authority": payment.provider_payment_id,
            "amount": int(payment.amount * 10),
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
    data = _http(
        requests.post,
        _now_base(config) + "/payment",
        headers={"x-api-key": config["api_key"]},
        json={
            "price_amount": str(payment.amount),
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
            or _decimal(data.get("price_amount")) != payment.amount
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
