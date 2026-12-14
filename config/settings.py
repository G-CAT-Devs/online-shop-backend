from datetime import timedelta
from pathlib import Path

import environ
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env(
    DEBUG=(bool, True),
    USE_SQLITE=(bool, False),
    USE_MINIO=(bool, False),
    ENABLE_FIELD_FILTER_PAGINATION=(bool, False),
    SANDBOX=(bool, True),
    ALLOWED_HOSTS=(list, ["localhost", "127.0.0.1"]),
    ALLOWED_CORS=(list, ["http://localhost:3000"]),
    CSRF_TRUSTED_ORIGINS=(list, ["http://localhost"]),
    SECURE_SSL_REDIRECT=(bool, False),
    SESSION_COOKIE_SECURE=(bool, False),
    CSRF_COOKIE_SECURE=(bool, False),
)

environ.Env.read_env(BASE_DIR / ".env")

SECRET_KEY = env("SECRET_KEY", default="django-insecure-CHANGE-ME-IN-PRODUCTION")
DEBUG = env("DEBUG")
ENABLE_FIELD_FILTER_PAGINATION = env("ENABLE_FIELD_FILTER_PAGINATION")
ALLOWED_HOSTS = env("ALLOWED_HOSTS")

if not DEBUG and (
    len(SECRET_KEY) < 50
    or SECRET_KEY.startswith("django-insecure-")
    or "change-me" in SECRET_KEY.lower()
    or "your-secret" in SECRET_KEY.lower()
):
    raise ImproperlyConfigured("Set a unique, random SECRET_KEY of at least 50 characters in production.")

# --- Application Definitions ---
DJANGO_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
]

THIRD_PARTY_APPS = [
    "rest_framework",
    "rest_framework_simplejwt",
    "rest_framework_simplejwt.token_blacklist",
    "corsheaders",
    "storages",
    "django_filters",
    "drf_yasg",
]

LOCAL_APPS = [
    "accounts.apps.AccountsConfig",
    "authentication.apps.AuthenticationConfig",
    "billing.apps.BillingConfig",
    "common",
    "panel.apps.PanelConfig",
    "dashboard.apps.DashboardConfig",
    "shop.apps.ShopConfig",
    "central_auth.apps.CentralAuthConfig",
    "shop_payments.apps.ShopPaymentsConfig",
    "shop_suppliers.apps.ShopSuppliersConfig",
    "wallet.apps.WalletConfig",
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

# --- Middleware ---
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

# --- URLs and WSGI ---
ROOT_URLCONF = "config.urls"

# --- Templates ---
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]
WSGI_APPLICATION = "config.wsgi.application"

# --- Custom User Model ---
AUTH_USER_MODEL = "accounts.User"

# --- Database Configuration ---
USE_SQLITE = env("USE_SQLITE")

if USE_SQLITE:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": env("DB_NAME", default="online_shop_db"),
            "USER": env("DB_USER", default="online_shop_user"),
            "PASSWORD": env("DB_PASSWORD", default=""),
            "HOST": env("DB_HOST", default="localhost"),
            "PORT": env("DB_PORT", default="5432"),
            "CONN_MAX_AGE": env.int("DB_CONN_MAX_AGE", default=60),
        }
    }

# --- Password Validation ---
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# --- Internationalization ---
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

# --- CORS (Cross-Origin Resource Sharing) ---
CORS_ALLOWED_ORIGINS = env("ALLOWED_CORS")
CORS_ALLOW_CREDENTIALS = env.bool("CORS_ALLOW_CREDENTIALS", default=False)
CSRF_TRUSTED_ORIGINS = env("CSRF_TRUSTED_ORIGINS")

# --- Static and Media Files (with MinIO/S3) ---
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "mediafiles"

# --- Ticket Attachments ---
TICKET_ATTACHMENT_MAX_FILE_SIZE = env.int(
    "TICKET_ATTACHMENT_MAX_FILE_SIZE",
    default=100 * 1024 * 1024,
)
TICKET_ATTACHMENT_MAX_FILES = env.int("TICKET_ATTACHMENT_MAX_FILES", default=5)
TICKET_ATTACHMENT_PRIVATE_ROOT = env(
    "TICKET_ATTACHMENT_PRIVATE_ROOT", default=str(BASE_DIR / "private_tickets")
)
TICKET_ATTACHMENT_BLOCKED_EXTENSIONS = env.list(
    "TICKET_ATTACHMENT_BLOCKED_EXTENSIONS",
    default=[".exe", ".bat", ".cmd", ".sh"],
)

# MinIO (S3) Storage Settings
USE_MINIO = env("USE_MINIO")

if USE_MINIO:
    AWS_ACCESS_KEY_ID = env("AWS_ACCESS_KEY_ID", default=None)
    AWS_SECRET_ACCESS_KEY = env("AWS_SECRET_ACCESS_KEY", default=None)
    AWS_STORAGE_BUCKET_NAME = env("AWS_STORAGE_BUCKET_NAME", default=None)
    AWS_S3_ENDPOINT_URL = env("AWS_S3_ENDPOINT_URL", default=None)
    AWS_S3_CUSTOM_DOMAIN = env("AWS_S3_CUSTOM_DOMAIN", default=None)
    AWS_S3_OBJECT_PARAMETERS = {"CacheControl": "max-age=86400"}
    AWS_S3_FILE_OVERWRITE = False
    AWS_DEFAULT_ACL = "public-read"
    AWS_QUERYSTRING_AUTH = False
    AWS_S3_SIGNATURE_VERSION = "s3v4"
    AWS_S3_ADDRESSING_STYLE = "path"
    AWS_S3_REGION_NAME = "us-east-1"

    STORAGES = {
        "default": {
            "BACKEND": "storages.backends.s3boto3.S3Boto3Storage",
        },
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
        },
    }

    # Construct the media URL from the custom domain
    protocol = env("AWS_S3_URL_PROTOCOL", default="http:")
    if AWS_S3_CUSTOM_DOMAIN:
        MEDIA_URL = f"{protocol}//{AWS_S3_CUSTOM_DOMAIN}/"
    else:
        MEDIA_URL = f"{AWS_S3_ENDPOINT_URL}/{AWS_STORAGE_BUCKET_NAME}/"

# --- Default Primary Key Type ---
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

API_AUTHENTICATION_CLASSES = [
    "rest_framework_simplejwt.authentication.JWTAuthentication",
]

if DEBUG:
    API_AUTHENTICATION_CLASSES.append("rest_framework.authentication.SessionAuthentication")

# --- Django REST Framework (DRF) & JWT Settings ---
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": tuple(API_AUTHENTICATION_CLASSES),
    "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticated",),
    "DEFAULT_RENDERER_CLASSES": (
        "config.renderers.ApiRenderer",
        "rest_framework.renderers.BrowsableAPIRenderer",
    ),
    "DEFAULT_FILTER_BACKENDS": (
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ),
    "DEFAULT_PAGINATION_CLASS": "config.pagination.DefaultPagination",
    "PAGE_SIZE": 10,
    "DEFAULT_THROTTLE_CLASSES": (
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ),
    "DEFAULT_THROTTLE_RATES": {
        "anon": env("REST_THROTTLE_ANON_RATE", default="200/hour"),
        "user": env("REST_THROTTLE_USER_RATE", default="1000/hour"),
        "auth_login": env("REST_THROTTLE_LOGIN_RATE", default="5/minute"),
        "auth_register": env("REST_THROTTLE_REGISTER_RATE", default="5/hour"),
        # Browser widget bursts (per IP). The bot server keeps its own scope:
        # sharing one IP bucket would starve real bot users behind one NAT.
        "auth_telegram_widget": env("REST_THROTTLE_TELEGRAM_WIDGET_RATE", default="20/minute"),
        # Bot server-to-server logins come from one service IP and burst on
        # /start storms; size this for that deployment (env-tunable).
        "auth_telegram_bot": env("REST_THROTTLE_TELEGRAM_BOT_RATE", default="600/minute"),
    },
    "EXCEPTION_HANDLER": "config.exception_handler.custom_exception_handler",
}

# --- SimpleJWT Settings ---
SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=env.int("JWT_ACCESS_LIFETIME_MINUTES", default=60)),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=env.int("JWT_REFRESH_LIFETIME_DAYS", default=7)),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "AUTH_HEADER_TYPES": ("Bearer",),
}

SWAGGER_SETTINGS = {
    "SECURITY_DEFINITIONS": {
        "Bearer": {
            "type": "apiKey",
            "name": "Authorization",
            "in": "header",
            "description": "Use: Bearer <access_token>",
        }
    },
    "PERSIST_AUTH": True,
    "USE_SESSION_AUTH": DEBUG,
    "LOGIN_URL": "/admin/login/",
    "LOGOUT_URL": "/swagger/logout/",
}

# --- Telegram identity (issue #26) ---
# Bot token: also used to verify the Telegram Login Widget HMAC on the web.
# Never expose it to clients; the widget verify happens server-side only.
SHOP_TELEGRAM_BOT_TOKEN = env("SHOP_TELEGRAM_BOT_TOKEN", default=None) or None
# Shared server-to-server key for POST /auth/telegram/bot-login/ (bot -> backend).
# Sent by the bot in the X-Telegram-Bot-Key header; never sent to Telegram users.
SHOP_TELEGRAM_BOT_LOGIN_KEY = env("SHOP_TELEGRAM_BOT_LOGIN_KEY", default=None) or None
# Login Widget freshness: a signed payload is replayable within this window
# by design, so keep it short (default 300s). Clock skew is a separate, small
# tolerance for clients whose clocks run ahead (default 60s).
SHOP_TELEGRAM_WIDGET_MAX_AGE_SECONDS = env.int("SHOP_TELEGRAM_WIDGET_MAX_AGE_SECONDS", default=300)
SHOP_TELEGRAM_WIDGET_CLOCK_SKEW_SECONDS = env.int(
    "SHOP_TELEGRAM_WIDGET_CLOCK_SKEW_SECONDS", default=60
)

# --- Payment Settings ---
SANDBOX = env("SANDBOX")
NOWPAYMENTS_API_KEY = env("NOWPAYMENTS_API_KEY", default=None)
NOWPAYMENTS_SANDBOX_API_KEY = env("NOWPAYMENTS_SANDBOX_API_KEY", default=None)

ZARINPAL_MERCHANT_ID = env("ZARINPAL_MERCHANT_ID", default=None)
CALLBACK_URL = env("CALLBACK_URL", default="https://example.com/payment/verify/")
CANCEL_URL = env("CANCEL_URL", default="https://example.com/payment/cancel/")

# --- Shop payments (shop_payments app) ---
# configuration.py reads these with getattr(settings, ...), so they must be
# mapped here or every gateway reports "not configured" even with a real .env.
# A gateway stays off unless its *_ENABLED is literally True AND its credentials
# are real; missing or placeholder values are refused before any HTTP call.
SHOP_PAYMENTS_ZARINPAL_ENABLED = env.bool("SHOP_PAYMENTS_ZARINPAL_ENABLED", default=False)
SHOP_PAYMENTS_ZARINPAL_MERCHANT_ID = env("SHOP_PAYMENTS_ZARINPAL_MERCHANT_ID", default="")
SHOP_PAYMENTS_ZARINPAL_CALLBACK_URL = env("SHOP_PAYMENTS_ZARINPAL_CALLBACK_URL", default="")
SHOP_PAYMENTS_ZARINPAL_SANDBOX = env.bool("SHOP_PAYMENTS_ZARINPAL_SANDBOX", default=False)

SHOP_PAYMENTS_PACKPAY_ENABLED = env.bool("SHOP_PAYMENTS_PACKPAY_ENABLED", default=False)
SHOP_PAYMENTS_PACKPAY_CLIENT_ID = env("SHOP_PAYMENTS_PACKPAY_CLIENT_ID", default="")
SHOP_PAYMENTS_PACKPAY_CLIENT_SECRET = env("SHOP_PAYMENTS_PACKPAY_CLIENT_SECRET", default="")
SHOP_PAYMENTS_PACKPAY_REFRESH_TOKEN = env("SHOP_PAYMENTS_PACKPAY_REFRESH_TOKEN", default="")
SHOP_PAYMENTS_PACKPAY_CALLBACK_URL = env("SHOP_PAYMENTS_PACKPAY_CALLBACK_URL", default="")
SHOP_PAYMENTS_PACKPAY_SANDBOX = env.bool("SHOP_PAYMENTS_PACKPAY_SANDBOX", default=False)

SHOP_PAYMENTS_NOWPAYMENTS_ENABLED = env.bool("SHOP_PAYMENTS_NOWPAYMENTS_ENABLED", default=False)
SHOP_PAYMENTS_NOWPAYMENTS_API_KEY = env("SHOP_PAYMENTS_NOWPAYMENTS_API_KEY", default="")
SHOP_PAYMENTS_NOWPAYMENTS_IPN_SECRET = env("SHOP_PAYMENTS_NOWPAYMENTS_IPN_SECRET", default="")
SHOP_PAYMENTS_NOWPAYMENTS_IPN_URL = env("SHOP_PAYMENTS_NOWPAYMENTS_IPN_URL", default="")
SHOP_PAYMENTS_NOWPAYMENTS_PAY_CURRENCY = env(
    "SHOP_PAYMENTS_NOWPAYMENTS_PAY_CURRENCY", default="usdttrc20"
)
SHOP_PAYMENTS_NOWPAYMENTS_SANDBOX = env.bool(
    "SHOP_PAYMENTS_NOWPAYMENTS_SANDBOX", default=False
)
SHOP_PAYMENTS_NOWPAYMENTS_AUTO_SETTLE_APPROVED = env.bool(
    "SHOP_PAYMENTS_NOWPAYMENTS_AUTO_SETTLE_APPROVED", default=False
)

# --- Shop FX / equivalent pricing ---
# The catalog price is authoritative. These settings only decide how that value
# is expressed when the customer pays through a gateway with another currency.
# SHOP_FX_USD_IRT_TOMAN: leave empty to use the live feed; any value here is an
# explicit operator override and wins over the market.
SHOP_FX_USD_IRT_TOMAN = env("SHOP_FX_USD_IRT_TOMAN", default="")
SHOP_FX_USD_IRT_MARGIN_PERCENT = env("SHOP_FX_USD_IRT_MARGIN_PERCENT", default="2")
# How many Telegram Stars the shop charges per US dollar. Not a market rate:
# stars cost the customer more than they settle to us.
SHOP_FX_STARS_PER_USD = env("SHOP_FX_STARS_PER_USD", default="75")
SHOP_FX_STARS_MAX_PER_INVOICE = env.int("SHOP_FX_STARS_MAX_PER_INVOICE", default=10000)

# --- Telegram (Stars payments and ops notifications) ---
# The bot owns the invoice for a Stars payment, so the backend needs the token
# only to prove a payment exists; the bot proves its identity with the service
# token on the confirm endpoint. Neither is ever sent to a client.
TELEGRAM_SHOP_BOT_TOKEN = env("TELEGRAM_SHOP_BOT_TOKEN", default="")
SHOP_BOT_SERVICE_TOKEN = env("SHOP_BOT_SERVICE_TOKEN", default="")
TELEGRAM_OPS_CHAT_ID = env("TELEGRAM_OPS_CHAT_ID", default="")
TELEGRAM_OPS_TOPIC_ID = env.int("TELEGRAM_OPS_TOPIC_ID", default=0)
TELEGRAM_OPS_BOT_TOKEN = env("TELEGRAM_OPS_BOT_TOKEN", default="")

# --- Supplier (reseller) credentials and catalog import ---
# Keys are read from the server-side .env only. They are never sent to a client.
SHOP_SUPPLIERS_AIX_API_KEY = env("AIX_API_KEY", default=None) or None
SHOP_SUPPLIERS_AKUNDING_API_KEY = env("AKUNDING_API_KEY", default=None) or None
# Dedicated Fernet key for delivery secrets; generate with cryptography.fernet.Fernet.
SHOP_SUPPLIERS_FERNET_KEY = env("SHOP_SUPPLIERS_FERNET_KEY", default=None) or None
# Markup applied when importing supplier prices (USDT) into the shop catalog.
SHOP_SUPPLIERS_IMPORT_MARGIN_PERCENT = env.int("SHOP_SUPPLIERS_IMPORT_MARGIN_PERCENT", default=25)
# Imported products are inactive until an operator reviews price/stock; this
# setting can be flipped at runtime with `manage.py sync_suppliers --no-review`.
SHOP_SUPPLIERS_IMPORT_REQUIRE_REVIEW = env.bool(
    "SHOP_SUPPLIERS_IMPORT_REQUIRE_REVIEW", default=True
)
# Scheduled catalog sync (Celery beat on the worker). Disabled unless the
# deployment turns it on and runs both `celery worker` and `celery beat`.
SHOP_SUPPLIERS_SYNC_ENABLED = env.bool("SHOP_SUPPLIERS_SYNC_ENABLED", default=False)
SHOP_SUPPLIERS_SYNC_MINUTES = env.int("SHOP_SUPPLIERS_SYNC_MINUTES", default=60)

# --- Catalogue enrichment (OmniRoute) ---
# The base URL and model are deployment configuration; the API key and the model
# are overridable at runtime in the admin (Shop settings), so an operator can
# change them without a redeploy. These are the defaults when the database row
# is empty. Keys are never rendered back to a client.
SHOP_ENRICH_LLM_BASE_URL = env(
    "SHOP_ENRICH_LLM_BASE_URL", default="https://api.gcat.ir/v1"
)
SHOP_ENRICH_LLM_MODEL = env("SHOP_ENRICH_LLM_MODEL", default="")
SHOP_ENRICH_LLM_API_KEY = env("SHOP_ENRICH_LLM_API_KEY", default="")
SHOP_ENRICH_LLM_TIMEOUT_SECONDS = env.int("SHOP_ENRICH_LLM_TIMEOUT_SECONDS", default=45)

# --- Auto-cancel stale pending orders ---
# Only orders with status="pending" AND no Payment row are cancelled.
# A "payment_pending" order, or any order with a Payment row, is NEVER
# auto-cancelled: money may already be in flight and this project's rule is
# reconcile, never automatic retry/cancel.
SHOP_ORDERS_AUTOCANCEL_ENABLED = env.bool("SHOP_ORDERS_AUTOCANCEL_ENABLED", default=True)
SHOP_ORDERS_AUTOCANCEL_MINUTES = env.int("SHOP_ORDERS_AUTOCANCEL_MINUTES", default=15)
SHOP_ORDERS_AUTOCANCEL_CHECK_SECONDS = env.int(
    "SHOP_ORDERS_AUTOCANCEL_CHECK_SECONDS", default=60
)

# Log to stdout/stderr. Do not write rotating log files from multiple workers.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "simple": {"format": "{levelname} {name} {message}", "style": "{"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "simple"},
    },
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", default="INFO")},
}

# --- Celery Settings ---
CELERY_BROKER_URL = env("CELERY_BROKER_URL", default="redis://localhost:6379/0")
CELERY_RESULT_BACKEND = env("CELERY_RESULT_BACKEND", default="redis://localhost:6379/0")
# Hourly supplier catalog sync; needs `celery beat` next to the worker.
CELERY_BEAT_SCHEDULE = {}
if SHOP_SUPPLIERS_SYNC_ENABLED:
    for _provider in ("aix", "akunding"):
        CELERY_BEAT_SCHEDULE[f"supplier-catalog-sync-{_provider}"] = {
            "task": "shop_suppliers.sync_supplier_catalog",
            "schedule": SHOP_SUPPLIERS_SYNC_MINUTES * 60,
            # Each task serializes itself in the database; expires drops a
            # backlog instead of replaying stale ticks after an outage.
            "args": (_provider,),
            "options": {"expires": SHOP_SUPPLIERS_SYNC_MINUTES * 60},
        }
    del _provider

# Release the stock reservation of an unpaid order instead of holding it for
# that customer forever. Only status="pending" orders without a Payment row are
# touched; `payment_pending` is reconciled by a human, never auto-cancelled.
if SHOP_ORDERS_AUTOCANCEL_ENABLED:
    CELERY_BEAT_SCHEDULE["shop-cancel-stale-pending-orders"] = {
        "task": "shop.cancel_stale_pending_orders",
        "schedule": SHOP_ORDERS_AUTOCANCEL_CHECK_SECONDS,
        # A backlog of ticks is useless: the next tick sees the same rows.
        "options": {"expires": SHOP_ORDERS_AUTOCANCEL_CHECK_SECONDS},
    }

# --- Production Security ---
SECURE_SSL_REDIRECT = env("SECURE_SSL_REDIRECT")
SESSION_COOKIE_SECURE = env("SESSION_COOKIE_SECURE")
CSRF_COOKIE_SECURE = env("CSRF_COOKIE_SECURE")
SECURE_HSTS_SECONDS = env.int("SECURE_HSTS_SECONDS", default=0)
SECURE_HSTS_INCLUDE_SUBDOMAINS = env.bool("SECURE_HSTS_INCLUDE_SUBDOMAINS", default=False)
SECURE_HSTS_PRELOAD = env.bool("SECURE_HSTS_PRELOAD", default=False)
# Enable this only behind an ingress that strips untrusted forwarded headers.
if env.bool("TRUST_PROXY_HTTPS", default=False):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
X_FRAME_OPTIONS = "DENY"

