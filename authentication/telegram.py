"""Telegram identity helpers for issue #26.

Two entry points, two trust models:

* **bot-login** — server-to-server. The Telegram bot asserts a ``telegram_id``
  it already knows from an authenticated Telegram update. The backend trusts
  that assertion only when the caller presents the shared bot-login key
  (``X-Telegram-Bot-Key`` header vs ``SHOP_TELEGRAM_BOT_LOGIN_KEY``). This is
  the **only provisioning path**: first login creates the shop account.
* **Login Widget** — browser. The payload is verified against Telegram's
  documented HMAC-SHA256 scheme with the bot token. The widget is
  **link-existing-only**: it never creates accounts and never links an
  identity to a presented session (not even a staff session). A valid
  signature only mints JWTs when the ``telegram_id`` is already provisioned
  (e.g. by the bot) and the user is active; everyone else is told to start
  the bot first. This mirrors the issue's "prefer link-existing" guidance and
  avoids implicit account-linking surprises.

Auto-provisioned users get an *unusable* password: password login must never
work for them until they deliberately set one from account settings.
"""

import hashlib
import hmac
import re
import secrets
import time

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction

from accounts.models import UserProfile

User = get_user_model()

INT64_MAX = 2**63 - 1

# Only these widget keys may participate in the HMAC canonicalization.
WIDGET_ALLOWED_KEYS = frozenset(
    {"id", "first_name", "last_name", "username", "photo_url", "auth_date", "hash"}
)

_HASH_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class TelegramAuthError(Exception):
    """Generic Telegram auth failure; messages stay non-sensitive."""

    def __init__(self, detail):
        super().__init__(detail)
        self.detail = detail


def _get_bot_token():
    return getattr(settings, "SHOP_TELEGRAM_BOT_TOKEN", None) or None


def _get_bot_login_key():
    return getattr(settings, "SHOP_TELEGRAM_BOT_LOGIN_KEY", None) or None


def _widget_max_age_seconds():
    """Signed-payload replay window. Short by design (default 300s)."""
    try:
        value = int(getattr(settings, "SHOP_TELEGRAM_WIDGET_MAX_AGE_SECONDS", 300))
    except (TypeError, ValueError):
        return 300
    return value if value > 0 else 300


def _widget_clock_skew_seconds():
    """Small positive tolerance for client clock drift into the future."""
    try:
        value = int(getattr(settings, "SHOP_TELEGRAM_WIDGET_CLOCK_SKEW_SECONDS", 60))
    except (TypeError, ValueError):
        return 60
    return max(value, 0)


def is_valid_telegram_id(value):
    """Strict positive signed-64-bit check (JSON int; bool/float/str rejected)."""
    return type(value) is int and 1 <= value <= INT64_MAX


def check_bot_login_key(provided):
    """Constant-time check of the shared bot-login key. Fails closed."""
    expected = _get_bot_login_key()
    if not expected or not provided:
        return False
    try:
        return hmac.compare_digest(str(provided).encode("utf-8"), expected.encode("utf-8"))
    except (TypeError, ValueError):
        return False


def verify_widget_payload(payload, now=None):
    """Verify a Telegram Login Widget payload.

    Canonicalization is Telegram's newline-joined ``key=value`` scheme, which
    is ambiguous if a value can contain CR/LF — so this verifier rejects,
    *before* any HMAC work: unknown keys, non-scalar values, CR/LF/NUL inside
    string values, non-integer ``id``/``auth_date`` (bool/float/str/overflow),
    and a ``hash`` that is not exactly 64 ASCII hex chars. The signature is
    then compared as ASCII bytes (``compare_digest`` raises ``TypeError`` on
    non-ASCII ``str`` — the regex gate removes that class of failure).

    Returns the verified payload dict on success. Raises
    :class:`TelegramAuthError` with a generic message on any failure.
    """
    bot_token = _get_bot_token()
    if not bot_token:
        raise TelegramAuthError("Telegram login is not configured.")

    if not isinstance(payload, dict):
        raise TelegramAuthError("Invalid Telegram payload.")

    allowed = WIDGET_ALLOWED_KEYS
    if any(key not in allowed for key in payload):
        raise TelegramAuthError("Invalid Telegram payload.")

    for value in payload.values():
        # Scalars only: str/int (bool is an int subclass — reject explicitly).
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise TelegramAuthError("Invalid Telegram payload.")
        if isinstance(value, str):
            if "\n" in value or "\r" in value or "\x00" in value:
                raise TelegramAuthError("Invalid Telegram payload.")
            # Lone surrogates (e.g. JSON "\ud800") cannot be UTF-8 encoded
            # for the HMAC canonicalization, and must never surface as a 500.
            try:
                value.encode("utf-8", errors="strict")
            except UnicodeEncodeError:
                raise TelegramAuthError("Invalid Telegram payload.") from None

    hash_value = payload.get("hash")
    # Telegram sends lowercase hex. Accept uppercase as equivalent hex (the
    # normalized signature bytes are identical), then compare as ASCII bytes.
    if isinstance(hash_value, str):
        hash_value = hash_value.lower()
    if not isinstance(hash_value, str) or not _HASH_RE.fullmatch(hash_value):
        raise TelegramAuthError("Invalid Telegram signature.")

    if not is_valid_telegram_id(payload.get("id")):
        raise TelegramAuthError("Invalid Telegram payload.")

    auth_date = payload.get("auth_date")
    if type(auth_date) is not int or not (0 <= auth_date <= INT64_MAX):
        raise TelegramAuthError("Invalid Telegram payload.")
    now = int(time.time()) if now is None else now
    # Freshness (replay window) is kept tight and separate from the small
    # tolerance granted to clients whose clocks run ahead of the server.
    max_age = _widget_max_age_seconds()
    clock_skew = _widget_clock_skew_seconds()
    if not (now - max_age <= auth_date <= now + clock_skew):
        raise TelegramAuthError("Telegram payload expired.")

    data_check_string = "\n".join(
        f"{key}={payload[key]}" for key in sorted(payload) if key != "hash"
    )
    try:
        canonical = data_check_string.encode("utf-8", errors="strict")
        secret_key = hashlib.sha256(bot_token.encode("utf-8")).digest()
    except (UnicodeEncodeError, AttributeError):
        raise TelegramAuthError("Invalid Telegram payload.") from None
    expected_hash = hmac.new(secret_key, canonical, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(
        expected_hash.encode("ascii"), hash_value.encode("ascii")
    ):
        raise TelegramAuthError("Invalid Telegram signature.")

    # Only the verified identity is returned; display names from the widget
    # payload are deliberately unused (bot-login is the provisioning path).
    return {"telegram_id": payload["id"]}


def resolve_telegram_user(telegram_id):
    """Resolve ``telegram_id`` to a shop user, provisioning on first login.

    Used by bot-login only. Existing profile (active user) -> that user.
    Otherwise creates a new user with a random username and an unusable
    password, plus the profile. Raises :class:`TelegramAuthError` for
    inactive users / conflicts.
    """
    try:
        with transaction.atomic():
            profile = (
                UserProfile.objects.select_related("user")
                .filter(telegram_id=telegram_id)
                .first()
            )
            if profile:
                if not profile.user.is_active:
                    raise TelegramAuthError("Telegram identity is not active.")
                return profile.user

            # Single save, unusable password set explicitly *before* insert:
            # password login can never work for bot-provisioned users.
            user = User(username="tg_" + secrets.token_hex(12))
            user.set_unusable_password()
            user.save()
            UserProfile.objects.create(user=user, telegram_id=telegram_id)
            return user
    except IntegrityError:
        # A concurrent request may have created the same identity/profile.
        profile = (
            UserProfile.objects.select_related("user")
            .filter(telegram_id=telegram_id)
            .first()
        )
        if profile and profile.user.is_active:
            return profile.user
        raise TelegramAuthError("Telegram identity conflict.") from None


def resolve_linked_telegram_user(telegram_id):
    """Widget path: return the already-provisioned user or raise.

    The Login Widget never provisions and never links to a presented
    session; the identity must already exist (bot-login created it) and the
    user must be active.
    """
    profile = (
        UserProfile.objects.select_related("user")
        .filter(telegram_id=telegram_id)
        .first()
    )
    if profile is None:
        raise TelegramAuthError("Telegram identity is not linked yet. Please start the bot first.")
    if not profile.user.is_active:
        raise TelegramAuthError("Telegram identity is not active.")
    return profile.user
