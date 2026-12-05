"""Read-only, bounded supplier catalog and USDT balance clients.

These clients deliberately expose no ordering operation and never modify shop
inventory.  Any malformed record invalidates the entire catalog response.
"""

import json
import re
import ssl
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime

import urllib3
from django.conf import settings
from django.views.decorators.debug import sensitive_variables
from urllib3.util import Timeout


class SupplierClientError(Exception):
    """Base class for sanitized supplier errors."""


class SupplierConfigurationError(SupplierClientError):
    """The supplier credential is absent or unusable."""


class SupplierTransportError(SupplierClientError):
    """The supplier could not be contacted successfully."""


class SupplierResponseError(SupplierClientError):
    """The supplier sent an invalid or unsupported response."""


class SupplierRateLimitError(SupplierClientError):
    """The supplier rate limited the request."""


_MAX_RESPONSE_BYTES = 5 * 1024 * 1024
_MAX_DESCRIPTION = 10_000
_MAX_STOCK = 2_147_483_647
_MAX_ATTEMPTS = 3
_MAX_RETRY_DELAY = 5.0
_CONNECT_TIMEOUT = 3.0
_READ_TIMEOUT = 8.0
_AMOUNT_RE = re.compile(r"[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?\Z", re.ASCII)


def _invalid_response():
    raise SupplierResponseError("Invalid supplier response")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("Invalid JSON number")


def _parse_integer(value):
    # Python 3.10 has no built-in integer string conversion limit. IDs may
    # contain at most 255 digits; bounding parsing prevents CPU exhaustion.
    if len(value.lstrip("-")) > 255:
        raise ValueError("Invalid JSON number")
    return int(value)


# Django's reporter redacts nested frames with DEBUG=False. Third-party APM
# traceback-local capture must separately be disabled or explicitly censored.
@sensitive_variables()
def _decode_json(body):
    failed = False
    try:
        result = json.loads(
            body.decode("utf-8"),
            parse_float=Decimal,
            parse_int=_parse_integer,
            parse_constant=_reject_constant,
            object_pairs_hook=_unique_object,
        )
    except (ValueError, UnicodeError, RecursionError, InvalidOperation, OverflowError):
        failed = True
    if failed:
        _invalid_response()
    return result


def _text(value, *, trim=False):
    if not isinstance(value, str):
        _invalid_response()
    if trim:
        value = value.strip()
    if (
        not value
        or len(value) > 255
        or value != value.strip()
        or any(
            ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF for char in value
        )
    ):
        _invalid_response()
    return value


def _aix_sku(value):
    return _text(value)


def _akunding_sku(value):
    if type(value) is not int or value <= 0 or value.bit_length() > 848:
        _invalid_response()
    return _text(str(value))


def _amount(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        _invalid_response()
    if isinstance(value, str) and (len(value) > 64 or not _AMOUNT_RE.fullmatch(value)):
        _invalid_response()
    failed = False
    try:
        number = Decimal(value)
    except (InvalidOperation, ValueError, OverflowError):
        failed = True
    if failed:
        _invalid_response()
    # Match DecimalField(max_digits=20, decimal_places=8), without rounding.
    if (
        not number.is_finite()
        or number.is_signed()
        or number.adjusted() > 11
        or number.as_tuple().exponent < -8
    ):
        _invalid_response()
    return number


def _stock(value):
    if type(value) is not int or not 0 <= value <= _MAX_STOCK:
        _invalid_response()
    return value


def _boolean(value):
    if type(value) is not bool:
        _invalid_response()
    return value


def _currency(record, *, required):
    if (required or "currency" in record) and record.get("currency") != "USDT":
        _invalid_response()


def _description(value):
    """Optional free text: tolerate absence, bound size, keep line breaks."""
    if value is None:
        return ""
    if not isinstance(value, str):
        _invalid_response()
    value = value.strip()
    if not value:
        return ""
    if len(value) > _MAX_DESCRIPTION or "\x00" in value:
        _invalid_response()
    try:
        value.encode("utf-8")
    except UnicodeError:
        _invalid_response()
    return value


def _retry_after(value):
    """Return a safe delay, or None when the header cannot be honored."""
    if not isinstance(value, str) or not value or len(value) > 128:
        return None
    if value.isascii() and value.isdigit():
        if len(value) > 10:
            return None
        delay = int(value)
    else:
        failed = False
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                return None
            delay = max(0.0, (date - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            failed = True
        if failed:
            return None
    if delay > _MAX_RETRY_DELAY:
        return None
    return delay


class _ReadOnlyClient:
    _SETTING_NAME = None
    _PRODUCTS_URL = None
    _BALANCE_URL = None

    @sensitive_variables()
    def __init__(self):
        key = getattr(settings, self._SETTING_NAME, None)
        if (
            not isinstance(key, str)
            or not key
            or any(not 33 <= ord(char) <= 126 for char in key)
        ):
            raise SupplierConfigurationError("Supplier credential is not configured")
        self._key = key
        failed = False
        try:
            # PoolManager does not consult the ambient HTTP(S)_PROXY variables.
            # TLS errors contain no request URL or headers (urllib3 may log them).
            context = ssl.create_default_context()
            context.verify_mode = ssl.CERT_REQUIRED
            self._pool = urllib3.PoolManager(ssl_context=context, retries=False)
        except Exception:
            failed = True
        if failed:
            raise SupplierTransportError("Supplier connection failed")

    @sensitive_variables()
    def _attempt(self, products):
        """Perform one fixed GET; discard all response data on failures."""
        url = self._PRODUCTS_URL if products else self._BALANCE_URL
        try:
            response = self._pool.request(
                "GET",
                url,
                headers={
                    "Authorization": f"Bearer {self._key}",
                    "Accept": "application/json",
                    "Accept-Encoding": "identity",
                },
                redirect=False,
                retries=False,
                preload_content=False,
                decode_content=False,
                timeout=Timeout(connect=_CONNECT_TIMEOUT, read=_READ_TIMEOUT),
            )
        except Exception:
            return "transport", None
        try:
            status = response.status
            if status == 429:
                return "rate", response.headers.get("Retry-After")
            if status in (500, 502, 503, 504):
                return "retry", response.headers.get("Retry-After")
            if status != 200:
                return "response", None
            encoding = response.headers.get("Content-Encoding", "identity")
            if not isinstance(encoding, str) or encoding.lower().strip() != "identity":
                return "response", None
            data = bytearray()
            while True:
                chunk = response.read(
                    min(65536, _MAX_RESPONSE_BYTES + 1 - len(data)), decode_content=False
                )
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > _MAX_RESPONSE_BYTES:
                    return "response", None
            return "ok", bytes(data)
        except Exception:
            return "transport", None
        finally:
            # Do not reuse a connection with an unread error or oversize body.
            try:
                response.close()
            except Exception:
                pass
            try:
                response.release_conn()
            except Exception:
                pass

    @sensitive_variables()
    def _get(self, products):
        if type(products) is not bool:
            raise SupplierClientError("Invalid supplier operation")
        for attempt in range(_MAX_ATTEMPTS):
            outcome, value = self._attempt(products)
            if outcome == "ok":
                return _decode_json(value)
            if outcome == "response":
                _invalid_response()
            if outcome == "rate":
                delay = _retry_after(value)
                if delay is None or attempt == _MAX_ATTEMPTS - 1:
                    raise SupplierRateLimitError("Supplier rate limit reached")
            else:
                if attempt == _MAX_ATTEMPTS - 1:
                    raise SupplierTransportError("Supplier connection failed")
                if value is not None:
                    delay = _retry_after(value)
                    if delay is None:
                        raise SupplierTransportError("Supplier connection failed")
                else:
                    delay = 0.25 * (2**attempt)
            failed = False
            try:
                time.sleep(delay)
            except Exception:
                failed = True
            if failed:
                raise SupplierTransportError("Supplier connection failed")
        raise SupplierTransportError("Supplier connection failed")

    @sensitive_variables()
    def list_products(self):
        payload = self._get(True)
        records = self._product_records(payload)
        if not isinstance(records, list):
            _invalid_response()
        products = []
        seen = set()
        for record in records:
            product = self._normalize_product(record)
            if product["external_sku"] in seen:
                _invalid_response()
            seen.add(product["external_sku"])
            products.append(product)
        return products

    @sensitive_variables()
    def get_balance(self):
        return self._normalize_balance(self._get(False))


class AixClient(_ReadOnlyClient):
    """AIX's official read-only catalog and balance endpoints."""

    _SETTING_NAME = "SHOP_SUPPLIERS_AIX_API_KEY"
    _PRODUCTS_URL = "https://api.aixstorex.com/api/products"
    _BALANCE_URL = "https://api.aixstorex.com/api/balance"

    def _product_records(self, payload):
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            _invalid_response()
        return payload.get("products")

    def _normalize_product(self, record):
        if not isinstance(record, dict):
            _invalid_response()
        _currency(record, required=True)
        stock = _stock(record.get("stock"))
        enabled = _boolean(record.get("api_order_enabled"))
        delivery = _text(record.get("delivery"))
        return {
            "external_sku": _aix_sku(record.get("id")),
            "name": _text(record.get("name"), trim=True),
            "description": _description(record.get("description")),
            "supplier_price": _amount(record.get("price")),
            "currency": "USDT",
            "supplier_stock": stock,
            "available": bool(stock and enabled and delivery == "instant"),
        }

    def _normalize_balance(self, payload):
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            _invalid_response()
        _currency(payload, required=True)
        return {"amount": _amount(payload.get("balance")), "currency": "USDT"}


class AkundingClient(_ReadOnlyClient):
    """Akunding's official read-only catalog and account endpoints."""

    _SETTING_NAME = "SHOP_SUPPLIERS_AKUNDING_API_KEY"
    _PRODUCTS_URL = "https://akunding.shop/api/v1/products?include_out_of_stock=true"
    _BALANCE_URL = "https://akunding.shop/api/v1/me"

    def _product_records(self, payload):
        return payload

    def _normalize_product(self, record):
        if not isinstance(record, dict):
            _invalid_response()
        _currency(record, required=False)
        stock = _stock(record.get("stock"))
        available = _boolean(record.get("available"))
        description = _description(record.get("description"))
        features = _description(record.get("features"))
        if features:
            description = f"{description}\n\n{features}".strip() if description else features
        return {
            "external_sku": _akunding_sku(record.get("id")),
            "name": _text(record.get("name"), trim=True),
            "description": description,
            "supplier_price": _amount(record.get("your_price")),
            "currency": "USDT",
            "supplier_stock": stock,
            "available": bool(stock and available),
        }

    def _normalize_balance(self, payload):
        if not isinstance(payload, dict):
            _invalid_response()
        _currency(payload, required=False)
        return {"amount": _amount(payload.get("balance")), "currency": "USDT"}
