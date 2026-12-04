"""Authenticated encryption for delivery material, separate from metadata.

Use a dedicated Fernet key supplied outside the database. Never log the input,
output, key, or exceptions arising from the cryptography implementation.
"""

import json

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.views.decorators.debug import sensitive_variables


class DeliveryCryptoError(Exception):
    """Sanitized encryption/decryption error."""


@sensitive_variables()
def _fernet():
    # Lazy import lets the read-only catalog work without the optional library.
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        raise ImproperlyConfigured(
            "The cryptography package is required for delivery encryption."
        ) from None
    key = getattr(settings, "SHOP_SUPPLIERS_FERNET_KEY", None)
    if not isinstance(key, (str, bytes)) or not key:
        raise ImproperlyConfigured("SHOP_SUPPLIERS_FERNET_KEY must be configured.") from None
    try:
        if isinstance(key, str):
            key = key.encode("ascii")
        return Fernet(key)
    except (TypeError, ValueError, UnicodeEncodeError):
        raise ImproperlyConfigured(
            "SHOP_SUPPLIERS_FERNET_KEY must be a valid Fernet key."
        ) from None


@sensitive_variables()
def encrypt_delivery(items):
    """Return ciphertext for a nonempty list of strings; do not log arguments."""
    cipher = _fernet()
    if (
        not isinstance(items, list)
        or not items
        or any(not isinstance(item, str) or not item for item in items)
    ):
        raise DeliveryCryptoError("Invalid delivery data.")
    try:
        payload = json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return cipher.encrypt(payload)
    except (TypeError, ValueError, UnicodeEncodeError):
        raise DeliveryCryptoError("Unable to encrypt delivery data.") from None


@sensitive_variables()
def decrypt_delivery(ciphertext):
    """Decrypt only after an owner authorization check by the caller."""
    cipher = _fernet()
    try:
        from cryptography.fernet import InvalidToken

        raw = cipher.decrypt(bytes(ciphertext))
        items = json.loads(raw.decode("utf-8"))
    except (InvalidToken, ValueError, TypeError, UnicodeDecodeError):
        raise DeliveryCryptoError("Unable to decrypt delivery data.") from None
    if (
        not isinstance(items, list)
        or not items
        or any(not isinstance(item, str) or not item for item in items)
    ):
        raise DeliveryCryptoError("Invalid delivery data.")
    return items
