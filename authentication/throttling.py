from hashlib import sha256

from rest_framework.settings import api_settings
from rest_framework.throttling import SimpleRateThrottle


class AuthenticationIPThrottle(SimpleRateThrottle):
    """Rate-limit authentication endpoints by IP, even for signed-in callers."""

    default_rate = None

    def get_rate(self):
        return api_settings.DEFAULT_THROTTLE_RATES.get(self.scope, self.default_rate)

    def get_cache_key(self, request, view):
        # Do not trust a client-supplied X-Forwarded-For unless the deployment has
        # explicitly configured DRF's number of trusted proxies.
        if api_settings.NUM_PROXIES is None:
            ident = request.META.get("REMOTE_ADDR")
        else:
            ident = self.get_ident(request)
        # Address representations can contain characters invalid in cache keys.
        ident_hash = sha256((ident or "unknown").encode("utf-8")).hexdigest()
        return self.cache_format % {"scope": self.scope, "ident": ident_hash}


class LoginIPThrottle(AuthenticationIPThrottle):
    scope = "auth_login"
    default_rate = "5/minute"


class RegisterIPThrottle(AuthenticationIPThrottle):
    scope = "auth_register"
    default_rate = "5/hour"


class TelegramWidgetIPThrottle(AuthenticationIPThrottle):
    scope = "auth_telegram_widget"
    default_rate = "20/minute"


class TelegramBotIPThrottle(AuthenticationIPThrottle):
    scope = "auth_telegram_bot"
    default_rate = "600/minute"
