"""NOWPayments' sorted JSON HMAC; malformed or ambiguous JSON fails closed."""

import hashlib
import hmac
import json
import math
import re
from decimal import Decimal

from django.views.decorators.debug import sensitive_variables


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _constant(_):
    raise ValueError("non-finite number")


def _number(value):
    if isinstance(value, int):
        if abs(value) > 9007199254740991:
            raise ValueError("integer outside interoperable range")
        return str(value)
    if not math.isfinite(value):
        raise ValueError("non-finite number")
    if value == 0:
        return "0"
    # JSON.stringify uses decimal notation on this interval, exponent outside it.
    raw = repr(value).lower()
    if 1e-6 <= abs(value) < 1e21:
        result = format(Decimal(raw), "f")
        if "." in result:
            result = result.rstrip("0").rstrip(".")
        return result
    # repr() may choose plain notation where ECMAScript chooses an exponent.
    if "e" not in raw:
        raw = format(value, ".15e")
    mantissa, exponent = raw.split("e")
    if "." in mantissa:
        mantissa = mantissa.rstrip("0").rstrip(".")
    exp = int(exponent)
    return mantissa + "e" + ("+" if exp >= 0 else "-") + str(abs(exp))


def canonical_json(value):
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float)):
        return _number(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, list):
        return "[" + ",".join(canonical_json(item) for item in value) + "]"
    if isinstance(value, dict):
        # ECMAScript orders integer index properties ahead of other properties.
        def sort_key(key):
            if len(key) <= 10 and re.fullmatch(r"0|[1-9][0-9]*", key) and int(key) < 4294967295:
                return (0, int(key))
            return (1, key.encode("utf-16-be"))

        try:
            keys = sorted(value, key=sort_key)
        except (ValueError, UnicodeError) as exc:
            raise ValueError("unsupported key") from exc
        return (
            "{"
            + ",".join(canonical_json(key) + ":" + canonical_json(value[key]) for key in keys)
            + "}"
        )
    raise ValueError("unsupported value")


@sensitive_variables("secret", "digest", "body", "signature", "payload", "canonical")
def verify_ipn(body, signature, secret):
    if not isinstance(signature, str) or not re.fullmatch(r"[0-9a-fA-F]{128}", signature):
        raise ValueError("missing or invalid signature")
    if len(body) > 65536:
        raise ValueError("payload too large")
    try:
        payload = json.loads(
            body.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant
        )
        if not isinstance(payload, dict):
            raise ValueError("object required")
        canonical = canonical_json(payload).encode("utf-8")
    except (ValueError, UnicodeError, RecursionError, OverflowError) as exc:
        raise ValueError("invalid json") from exc
    digest = hmac.new(secret.encode("utf-8"), canonical, hashlib.sha512).hexdigest()
    if not hmac.compare_digest(digest, signature.lower()):
        raise ValueError("signature mismatch")
    return payload
