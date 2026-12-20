"""The bot's own session endpoint and the public FX rate.

The rule that matters: a Telegram customer buys without being asked to sign in,
and they get exactly one account no matter how many times they come back.
"""

from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

TOKEN = "test-bot-service-token-0123456789abcdef"


@override_settings(
    SHOP_BOT_SERVICE_TOKEN=TOKEN,
    REST_FRAMEWORK={
        "DEFAULT_AUTHENTICATION_CLASSES": (),
        "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.AllowAny",),
        "DEFAULT_RENDERER_CLASSES": ("rest_framework.renderers.JSONRenderer",),
        "EXCEPTION_HANDLER": "config.exception_handler.custom_exception_handler",
    },
)
class BotSessionTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()

    def post(self, body=None, token=TOKEN):
        headers = {"HTTP_X_BOT_TOKEN": token} if token else {}
        return self.client.post(
            "/api/v1/bot/session/", body or {"telegram_id": 1233436929}, format="json", **headers
        )

    def test_a_new_telegram_user_gets_an_account_and_tokens(self):
        response = self.post()
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()["data"]

        self.assertTrue(data["access"])
        self.assertTrue(data["refresh"])
        self.assertTrue(data["user"]["created"])

        user = get_user_model().objects.get(username="tg_1233436929")
        self.assertFalse(user.has_usable_password())
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)

    def test_the_same_user_is_reused_not_duplicated(self):
        self.post()
        response = self.post()
        data = response.json()["data"]
        self.assertFalse(data["user"]["created"])
        self.assertEqual(
            get_user_model().objects.filter(username="tg_1233436929").count(), 1
        )

    def test_the_tokens_work_on_a_protected_endpoint(self):
        access = self.post().json()["data"]["access"]
        api = APIClient()
        api.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        response = api.get("/api/v1/shop/orders/")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["data"]["total_results"], 0)

    def test_a_wrong_or_missing_bot_token_is_refused(self):
        for token in (None, "", "wrong-token", TOKEN[:-1]):
            with self.subTest(token=token):
                self.assertEqual(self.post(token=token).status_code, 401)

    def test_a_customer_jwt_is_not_enough(self):
        response = self.client.post(
            "/api/v1/bot/session/", {"telegram_id": 1}, format="json"
        )
        self.assertEqual(response.status_code, 401)

    def test_bad_telegram_ids_are_rejected(self):
        for value in (None, "", "abc", 0, -5, True, 10**20):
            with self.subTest(value=value):
                response = self.post({"telegram_id": value})
                self.assertEqual(response.status_code, 400, response.content)

    def test_unexpected_fields_are_rejected(self):
        self.assertEqual(self.post({"telegram_id": 1, "is_staff": True}).status_code, 400)


@override_settings(
    SHOP_FX_USD_IRT_TOMAN="",
    REST_FRAMEWORK={
        "DEFAULT_AUTHENTICATION_CLASSES": (),
        "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.AllowAny",),
        "DEFAULT_RENDERER_CLASSES": ("rest_framework.renderers.JSONRenderer",),
        "EXCEPTION_HANDLER": "config.exception_handler.custom_exception_handler",
    },
)
class FxRateTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()

    def test_the_rate_is_public(self):
        with patch("shop_payments.fx.usd_irt_toman", return_value=Decimal("292500")):
            response = self.client.get("/api/v1/shop/fx/")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["data"]["usd_irt_toman"], "292500")
        self.assertEqual(response.json()["data"]["display_markup_percent"], "20")

    def test_the_display_markup_follows_the_admin_setting(self):
        from shop.models import ShopSetting

        ShopSetting.put(ShopSetting.Key.DISPLAY_MARKUP_PERCENT, "15")
        with patch("shop_payments.fx.usd_irt_toman", return_value=Decimal("292500")):
            response = self.client.get("/api/v1/shop/fx/")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["data"]["display_markup_percent"], "15")

    def test_a_broken_markup_falls_back_to_20(self):
        from shop.models import ShopSetting

        ShopSetting.put(ShopSetting.Key.DISPLAY_MARKUP_PERCENT, "not-a-number")
        with patch("shop_payments.fx.usd_irt_toman", return_value=Decimal("292500")):
            response = self.client.get("/api/v1/shop/fx/")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["data"]["display_markup_percent"], "20")

    def test_an_unavailable_rate_is_503_not_a_guess(self):
        from shop_payments import fx

        with patch("shop_payments.fx.usd_irt_toman", side_effect=fx.RateUnavailable("down")):
            response = self.client.get("/api/v1/shop/fx/")
        self.assertEqual(response.status_code, 503)
