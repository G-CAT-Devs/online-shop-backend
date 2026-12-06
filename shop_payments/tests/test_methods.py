"""The client must be able to see every way to pay, with equivalent amounts."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.cache import cache

from shop.models import Order
from shop_payments.tests.base import (
    PACKPAY_CALLBACK_URL,
    PACKPAY_CLIENT_ID,
    PACKPAY_CLIENT_SECRET,
    PACKPAY_REFRESH_TOKEN,
    PaymentIntegrationTestCase,
)

METHODS_SETTINGS = {
    "SHOP_PAYMENTS_PACKPAY_ENABLED": True,
    "SHOP_PAYMENTS_PACKPAY_CLIENT_ID": PACKPAY_CLIENT_ID,
    "SHOP_PAYMENTS_PACKPAY_CLIENT_SECRET": PACKPAY_CLIENT_SECRET,
    "SHOP_PAYMENTS_PACKPAY_REFRESH_TOKEN": PACKPAY_REFRESH_TOKEN,
    "SHOP_PAYMENTS_PACKPAY_CALLBACK_URL": PACKPAY_CALLBACK_URL,
    "SHOP_PAYMENTS_ZARINPAL_ENABLED": False,
    "SHOP_FX_USD_IRT_TOMAN": "300000",
    "SHOP_FX_USD_IRT_MARGIN_PERCENT": "0",
    "SHOP_FX_STARS_PER_USD": "80",
    "TELEGRAM_SHOP_BOT_TOKEN": "1234:test-token-value",
}


class PaymentMethodsTests(PaymentIntegrationTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        context = self.settings(**METHODS_SETTINGS)
        context.enable()
        self.addCleanup(context.disable)

    def order(self, currency="USD", total="10.00", status="pending", user=None):
        return Order.objects.create(
            user=user or self.user,
            total_amount=Decimal(total),
            currency=currency,
            status=status,
        )

    def get(self, order, client=None):
        return (client or self.client).get(f"/methods/?order_id={order.pk}")

    def test_returns_every_method_with_an_equivalent_amount(self):
        response = self.get(self.order("USD", "10.00"))
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()["data"]

        self.assertEqual(data["currency"], "USD")
        self.assertEqual(data["total_amount"], "10.00")

        by_name = {m["method"]: m for m in data["methods"]}
        self.assertEqual(
            set(by_name),
            {"packpay", "nowpayments", "telegram_stars", "zarinpal"},
            "every method must appear, enabled or not",
        )

        # 10 USD at 300 000 toman/USD
        self.assertTrue(by_name["packpay"]["enabled"])
        self.assertEqual(by_name["packpay"]["charge_amount"], "3000000")
        self.assertEqual(by_name["packpay"]["charge_currency"], "IRT")

        # 10 USD at 80 stars/USD
        self.assertTrue(by_name["telegram_stars"]["enabled"])
        self.assertEqual(by_name["telegram_stars"]["charge_amount"], "800")
        self.assertEqual(by_name["telegram_stars"]["charge_currency"], "XTR")

        self.assertTrue(by_name["nowpayments"]["enabled"])
        self.assertEqual(by_name["nowpayments"]["charge_amount"], "10.00")
        self.assertEqual(by_name["nowpayments"]["charge_currency"], "USD")

    def test_unavailable_methods_carry_a_reason(self):
        response = self.get(self.order())
        by_name = {m["method"]: m for m in response.json()["data"]["methods"]}
        self.assertFalse(by_name["zarinpal"]["enabled"])
        self.assertEqual(by_name["zarinpal"]["reason"], "not_configured")

    def test_stars_without_a_bot_token_is_refused(self):
        with self.settings(TELEGRAM_SHOP_BOT_TOKEN=""):
            response = self.get(self.order())
        by_name = {m["method"]: m for m in response.json()["data"]["methods"]}
        self.assertFalse(by_name["telegram_stars"]["enabled"])
        self.assertEqual(by_name["telegram_stars"]["reason"], "not_configured")

    def test_irt_order_is_quoted_the_same_value_in_stars(self):
        response = self.get(self.order("IRT", "3000000"))
        by_name = {m["method"]: m for m in response.json()["data"]["methods"]}
        # 3 000 000 toman / 300 000 = 10 USD -> 800 stars
        self.assertEqual(by_name["telegram_stars"]["charge_amount"], "800")
        self.assertEqual(by_name["packpay"]["charge_amount"], "3000000")

    def test_no_gateway_is_contacted(self):
        self.get(self.order())
        self.mock_post.assert_not_called()
        self.mock_get.assert_not_called()

    # --- authorisation -------------------------------------------------------
    def test_another_users_order_is_404(self):
        other = get_user_model().objects.create_user(username="someone-else")
        stranger = __import__("rest_framework.test", fromlist=["APIClient"]).APIClient()
        stranger.force_authenticate(user=other)
        self.assertEqual(self.get(self.order(), client=stranger).status_code, 404)

    def test_anonymous_is_rejected(self):
        anonymous = __import__("rest_framework.test", fromlist=["APIClient"]).APIClient()
        self.assertIn(self.get(self.order(), client=anonymous).status_code, (401, 403))

    def test_paid_order_is_not_payable(self):
        self.assertEqual(self.get(self.order(status="paid")).status_code, 409)

    def test_missing_or_invalid_order_id(self):
        self.assertEqual(self.client.get("/methods/").status_code, 400)
        self.assertEqual(self.client.get("/methods/?order_id=nope").status_code, 400)


