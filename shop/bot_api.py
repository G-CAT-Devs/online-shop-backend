"""Endpoints the Telegram bot needs that a customer never calls.

`POST /api/v1/bot/session/`
    The bot proves itself with the bot service token, names a Telegram user, and
    gets back JWTs for that user's automatic account. It is how someone can buy
    from the bot without ever being asked to sign in.

`GET /api/v1/shop/fx/`
    The live USD/IRT rate, so a client can show a toman price next to a dollar
    one, plus the staff-configured ``display_markup_percent`` the client adds on
    top of the converted catalogue price. The markup is display-only; the
    payment quote keeps its own margin in ``shop_payments.quotes``.

Trust model for the session endpoint:

- The bot service token is the only credential. A customer JWT does not work
  here, and the token is compared in constant time.
- The new account is created with an unusable password and a name derived from
  the Telegram id. It never becomes staff, and it cannot be logged into as a
  password account.
- An existing account is reused, never duplicated, so a returning customer keeps
  one order history.
"""

from __future__ import annotations

import hmac
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.views.decorators.debug import sensitive_variables
from rest_framework import permissions
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import UserProfile
from shop_payments import fx

User = get_user_model()


def _authorised(request) -> bool:
    expected = getattr(settings, "SHOP_BOT_SERVICE_TOKEN", "") or ""
    provided = request.headers.get("X-Bot-Token", "") or ""
    if len(expected) < 24 or not provided:
        return False
    return hmac.compare_digest(str(expected), str(provided))


def _valid_telegram_id(value) -> int | None:
    """Strict positive signed-64-bit id, matching authentication.telegram.

    bool/float/str are rejected: the same Telegram account must never resolve
    to different identities depending on which endpoint a client calls.
    """
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        return None
    return value


@sensitive_variables("request")
@api_view(["POST"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
def bot_session(request):
    if not _authorised(request):
        return Response({"detail": "Not authorised."}, status=401)

    data = request.data if isinstance(request.data, dict) else {}
    if not set(data) <= {"telegram_id", "username", "first_name"}:
        return Response({"detail": "Unexpected field."}, status=400)

    telegram_id = _valid_telegram_id(data.get("telegram_id"))
    if telegram_id is None:
        return Response({"detail": "A valid telegram_id is required."}, status=400)

    # One customer, one account: this endpoint and the Telegram bot-login
    # (authentication.telegram) both resolve the same UserProfile.telegram_id,
    # so a customer never gets a second Django user from a different entry
    # point. The legacy tg_<id> account is adopted when it is the only match.
    with transaction.atomic():
        profile = UserProfile.objects.select_related("user").filter(telegram_id=telegram_id).first()
        if profile is not None:
            user, created = profile.user, False
        else:
            username = f"tg_{telegram_id}"
            legacy = User.objects.filter(username=username).first()
            # Adopt a legacy bot account only when it is unclaimed AND has no
            # usable password: otherwise a Telegram user could take over a
            # web account that merely happens to use this username.
            if (
                legacy is not None
                and not legacy.has_usable_password()
                and not UserProfile.objects.filter(user=legacy).exists()
            ):
                user, created = legacy, False
                UserProfile.objects.create(user=user, telegram_id=telegram_id)
            elif legacy is not None:
                return Response({"detail": "Account name conflict."}, status=409)
            else:
                user = User(username=username)
                # No password: this account only exists to hold orders placed
                # in the bot. It is upgraded when its owner signs up.
                user.set_unusable_password()
                user.save()
                UserProfile.objects.create(user=user, telegram_id=telegram_id)
                created = True
        if not user.is_active:
            return Response({"detail": "Not authorised."}, status=401)
        first_name = str(data.get("first_name") or "")[:150]
        if created and first_name:
            user.first_name = first_name
            user.save(update_fields=["first_name"])

    refresh = RefreshToken.for_user(user)
    return Response(
        {
            "access": str(refresh.access_token),
            "refresh": str(refresh),
            "user": {
                "id": user.pk,
                "username": user.username,
                "created": created,
            },
        }
    )


DEFAULT_DISPLAY_MARKUP_PERCENT = Decimal("20")


def display_markup_percent() -> Decimal:
    """Staff-configured catalogue markup percentage; 20 when unset or invalid."""
    from shop.models import ShopSetting

    raw = ShopSetting.get(ShopSetting.Key.DISPLAY_MARKUP_PERCENT, "")
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return DEFAULT_DISPLAY_MARKUP_PERCENT
    if not value.is_finite() or value < 0:
        return DEFAULT_DISPLAY_MARKUP_PERCENT
    return value


@api_view(["GET"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
def fx_rate(request):
    try:
        toman = fx.usd_irt_toman()
    except fx.RateUnavailable:
        return Response({"detail": "The exchange rate is unavailable."}, status=503)
    return Response(
        {
            "usd_irt_toman": str(toman),
            "display_markup_percent": str(display_markup_percent()),
            "currency": "IRT",
            "source": "TGJU",
        }
    )


__all__ = ["bot_session", "display_markup_percent", "fx_rate"]
