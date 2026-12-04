"""Standalone in-memory test settings, never imported by the host configuration."""

SECRET_KEY = "supplier-isolated-test-only"
DEBUG = False
USE_TZ = True
ROOT_URLCONF = "shop_suppliers.urls"
INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "rest_framework",
    "shop.apps.ShopConfig",
    "shop_suppliers.apps.ShopSuppliersConfig",
]
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (),
    "DEFAULT_RENDERER_CLASSES": ("rest_framework.renderers.JSONRenderer",),
    "UNAUTHENTICATED_USER": "django.contrib.auth.models.AnonymousUser",
}
