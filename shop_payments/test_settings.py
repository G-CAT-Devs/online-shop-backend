"""Self-contained test configuration; never used as production settings."""

SECRET_KEY = "isolated-payment-tests-only"
DEBUG = False
USE_TZ = True
ROOT_URLCONF = "shop_payments.urls"
INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "rest_framework",
    "common",
    "shop",
    "shop_payments",
]
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
