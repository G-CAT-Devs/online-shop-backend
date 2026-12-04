from urllib.parse import urlsplit

import requests
from django.conf import settings

REQUEST_TIMEOUT = 10
GATEWAY_ERROR = "Unable to process payment with the payment gateway."
PAYMENT_STATUSES = {
    "waiting",
    "confirming",
    "confirmed",
    "sending",
    "partially_paid",
    "finished",
    "failed",
    "refunded",
    "expired",
}


def _valid_invoice_url(value):
    """Only return secure checkout links hosted by the payment provider."""
    if not isinstance(value, str) or any(ord(char) <= 32 or ord(char) == 127 for char in value):
        return False
    try:
        url = urlsplit(value)
        hostname = url.hostname
        return (
            url.scheme == "https"
            and hostname is not None
            and (hostname == "nowpayments.io" or hostname.endswith(".nowpayments.io"))
            and url.netloc.lower() in (hostname, hostname + ":443")
            and url.username is None
            and url.password is None
            and url.port in (None, 443)
        )
    except ValueError:
        return False


def _valid_payment_id(value):
    # NOWPayments payment IDs are decimal numbers, not paths or URL parameters.
    return (
        isinstance(value, (str, int))
        and not isinstance(value, bool)
        and str(value).isascii()
        and str(value).isdigit()
    )


class NowPaymentsClient:
    API_KEY = settings.NOWPAYMENTS_API_KEY
    if settings.SANDBOX:
        API_KEY = settings.NOWPAYMENTS_SANDBOX_API_KEY
        BASE_URL = "https://api-sandbox.nowpayments.io/v1"
    else:
        API_KEY = settings.NOWPAYMENTS_API_KEY
        BASE_URL = "https://api.nowpayments.io/v1"

    @classmethod
    def pay(cls, amount, description, order_id, price_currency="usd", pay_currency="btc"):
        url = f"{cls.BASE_URL}/invoice"
        ipn_callback_url = settings.CALLBACK_URL
        headers = {"x-api-key": cls.API_KEY, "Content-Type": "application/json"}
        payload = {
            "price_amount": amount,
            "price_currency": price_currency,
            "pay_currency": pay_currency,
            "order_id": order_id,
            "order_description": description,
        }
        if ipn_callback_url:
            payload["success_url"] = ipn_callback_url
            payload["cancel_url"] = settings.CANCEL_URL

        try:
            response = requests.post(
                url, json=payload, headers=headers, timeout=REQUEST_TIMEOUT, allow_redirects=False
            )
            if not 200 <= response.status_code < 300:
                return {"status": False, "error": GATEWAY_ERROR}
            invoice_data = response.json()
        except (requests.exceptions.RequestException, ValueError):
            return {"status": False, "error": GATEWAY_ERROR}

        if (
            isinstance(invoice_data, dict)
            and _valid_invoice_url(invoice_data.get("invoice_url"))
            and _valid_payment_id(invoice_data.get("id"))
        ):
            return {
                "status": True,
                "url": invoice_data["invoice_url"],
                "payment_id": invoice_data["id"],
            }
        return {"status": False, "error": GATEWAY_ERROR}

    @classmethod
    def verify(cls, payment_id):
        if not _valid_payment_id(payment_id):
            return {"status": False, "data": {}, "error": GATEWAY_ERROR}
        url = f"{cls.BASE_URL}/payment/{payment_id}"
        headers = {"x-api-key": cls.API_KEY}
        try:
            response = requests.get(
                url, headers=headers, timeout=REQUEST_TIMEOUT, allow_redirects=False
            )
            if not 200 <= response.status_code < 300:
                return {"status": False, "data": {}, "error": GATEWAY_ERROR}
            data = response.json()
        except (requests.exceptions.RequestException, ValueError):
            return {"status": False, "data": {}, "error": GATEWAY_ERROR}

        if (
            not isinstance(data, dict)
            or not isinstance(data.get("payment_status"), str)
            or data["payment_status"] not in PAYMENT_STATUSES
            or not _valid_payment_id(data.get("payment_id"))
            or str(data["payment_id"]) != str(payment_id)
        ):
            return {"status": False, "data": {}, "error": GATEWAY_ERROR}
        return {"status": data["payment_status"] == "finished", "data": data}
