"""Choosing a payment method at checkout.

The quote is frozen on the payment before any gateway is contacted, and an
unsupported or unconfigured method fails loudly instead of falling back.
"""

from decimal import Decimal

from django.core.cache import cache

from shop.models import Order
from shop_payments.models import Payment
from shop_payments.tests.base import (
    PACKPAY_CALLBACK_URL,
    PACKPAY_CLIENT_ID,
    PACKPAY_CLIENT_SECRET,
    PACKPAY_REFERENCE,
    PACKPAY_REFRESH_TOKEN,
    PaymentIntegrationTestCase,
)

SETTINGS = {
    "SHOP_PAYMENTS_PACKPAY_ENABLED": True,
    "SHOP_PAYMENTS_PACKPAY_CLIENT_ID": PACKPAY_CLIENT_ID,
    "SHOP_PAYMENTS_PACKPAY_CLIENT_SECRET": PACKPAY_CLIENT_SECRET,
    "SHOP_PAYMENTS_PACKPAY_REFRESH_TOKEN": PACKPAY_REFRESH_TOKEN,
    "SHOP_PAYMENTS_PACKPAY_CALLBACK_URL": PACKPAY_CALLBACK_URL,
    "SHOP_PAYMENTS_ZARINPAL_ENABLED": False,
    "SHOP_FX_USD_IRT_TOMAN": "300000",
    "SHOP_FX_USD_IRT_MARGIN_PERCENT": "0",
}


class InitiateWithMethodTests(PaymentIntegrationTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        context = self.settings(**SETTINGS)
        context.enable()
        self.addCleanup(context.disable)
        self.mock_post.side_effect = self._route

    def _route(self, url, **kwargs):
        """Answer the OAuth, PackPay and NOWPayments calls by URL."""
        if "/oauth/token" in url:
            return self.provider_response(
                {"access_token": "access-token", "expires_in": 80000,
                 "refresh_token": PACKPAY_REFRESH_TOKEN}
            )
        if "packpay" in str(kwargs.get("params", {}).get("callback_url", "")) or "/api/v2/purchase" in url:
            return self.provider_response(
                {"status": "0", "message": "successful", "reference_code": PACKPAY_REFERENCE}
            )
        # NOWPayments create
        return self.provider_response(
            {
                "payment_id": 10001,
                "order_id": kwargs["json"]["order_id"],
                "price_amount": 10,
                "price_currency": "usd",
                "payment_status": "waiting",
                "pay_amount": "10",
                "pay_currency": "usdttrc20",
                "pay_address": "wallet",
            }
        )

    def order(self, currency="USD", total="10.00"):
        return Order.objects.create(
            user=self.user,
            total_amount=Decimal(total),
            currency=currency,
            status="pending",
        )

    def start(self, order, **body):
        return self.client.post(
            "/initiate/", {"order_id": str(order.pk), **body}, format="json"
        )

    def test_explicit_method_freezes_the_quote_before_the_gateway_call(self):
        order = self.order("USD", "10.00")
        response = self.start(order, method="packpay")
        self.assertIn(response.status_code, (200, 201), response.content)

        payment = Payment.objects.get(order=order)
        self.assertEqual(payment.provider, "packpay")
        # 10 USD at 300 000 toman/USD
        self.assertEqual(payment.charge_amount, Decimal("3000000"))
        self.assertEqual(payment.charge_currency, "IRT")
        self.assertIsNotNone(payment.quoted_at)
        self.assertIsNotNone(payment.quote_expires_at)
        # The order value stays authoritative in its own currency.
        self.assertEqual(payment.amount, Decimal("10.00"))
        self.assertEqual(payment.currency, "USD")

    def test_omitting_the_method_keeps_the_old_behaviour(self):
        order = self.order("USD", "10.00")
        response = self.start(order)  # no method: routed by currency
        self.assertIn(response.status_code, (200, 201), response.content)
        payment = Payment.objects.get(order=order)
        self.assertEqual(payment.provider, "nowpayments")
        self.assertIsNone(payment.charge_amount)

    def test_an_unconfigured_method_is_refused_not_swapped(self):
        order = self.order("USD", "10.00")
        response = self.start(order, method="zarinpal")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(Payment.objects.filter(order=order).count(), 0)
        self.mock_post.assert_not_called()

    def test_an_unknown_method_is_refused(self):
        order = self.order("USD", "10.00")
        self.assertEqual(self.start(order, method="bitcoin").status_code, 409)
        self.assertEqual(Payment.objects.filter(order=order).count(), 0)

    def test_extra_fields_are_still_rejected(self):
        order = self.order()
        response = self.start(order, amount="1.00")
        self.assertEqual(response.status_code, 400, response.content)

    def test_order_id_is_still_required(self):
        response = self.client.post("/initiate/", {"method": "packpay"}, format="json")
        self.assertEqual(response.status_code, 400, response.content)

    def test_a_second_initiation_returns_the_same_payment(self):
        order = self.order("USD", "10.00")
        first = self.start(order, method="packpay")
        second = self.start(order, method="packpay")
        self.assertIn(first.status_code, (200, 201))
        self.assertEqual(second.status_code, 200, second.content)
        self.assertEqual(Payment.objects.filter(order=order).count(), 1)


