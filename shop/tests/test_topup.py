"""Custom-amount wallet top-ups.

The customer names an amount; the server never guesses one. The top-up is an
order with no items, so it rides the exact same payment path (frozen quote,
gateway confirmation, reconciliation) as a product order. The wallet is credited
only after the payment is definitively paid, and only once per order.
"""

from decimal import Decimal

from django.test import TestCase, override_settings

from rest_framework.test import APIClient

from shop.models import Order
from shop.services import Conflict, create_topup_order
from shop_payments.models import Payment
from shop_payments.tests.base import PaymentIntegrationTestCase
from wallet.models import WalletTransaction
from wallet.services import get_wallet

SETTINGS = {
    "SHOP_PAYMENTS_ZARINPAL_ENABLED": False,
    "SHOP_FX_USD_IRT_TOMAN": "300000",
    "SHOP_FX_USD_IRT_MARGIN_PERCENT": "0",
    "SHOP_FX_STARS_PER_USD": "80",
    "SHOP_BOT_SERVICE_TOKEN": "bot-service-token-for-tests-0123456789",
    "TELEGRAM_SHOP_BOT_TOKEN": "8072933461:AA-test-bot-token-not-real-xyz",
}


@override_settings(**SETTINGS)
class TopupOrderTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model

        self.user = get_user_model().objects.create_user(username="topup-owner")

    def test_a_topup_order_has_the_requested_amount_and_no_items(self):
        order, created = create_topup_order(
            user=self.user, amount=Decimal("25.00"), currency="USD", key="topup-key-1"
        )
        self.assertTrue(created)
        self.assertEqual(order.total_amount, Decimal("25.00"))
        self.assertEqual(order.currency, "USD")
        self.assertFalse(order.items.exists())
        self.assertEqual(order.status, "pending")

    def test_the_same_key_returns_the_same_order(self):
        first, _ = create_topup_order(
            user=self.user, amount=Decimal("10"), currency="USD", key="same-key"
        )
        second, created = create_topup_order(
            user=self.user, amount=Decimal("10"), currency="USD", key="same-key"
        )
        self.assertFalse(created)
        self.assertEqual(first.pk, second.pk)

    def test_the_same_key_with_another_amount_is_refused(self):
        create_topup_order(user=self.user, amount=Decimal("10"), currency="USD", key="k")
        with self.assertRaises(Conflict):
            create_topup_order(user=self.user, amount=Decimal("99"), currency="USD", key="k")

    def test_a_zero_or_negative_amount_is_refused(self):
        for amount in (Decimal("0"), Decimal("-5")):
            with self.assertRaises(Exception):
                create_topup_order(user=self.user, amount=amount, currency="USD", key="z")


@override_settings(**SETTINGS, ROOT_URLCONF="config.urls")
class TopupEndpointTests(PaymentIntegrationTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(user=self.user)
        self.provider_client = self.client
        context = self.settings(**SETTINGS)
        context.enable()
        self.addCleanup(context.disable)

    def test_the_endpoint_creates_a_payable_order(self):
        response = self.client.post(
            "/api/v1/shop/orders/topups/",
            {"amount": "25.00", "currency": "USD"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="bot-topup-1",
        )
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()["data"]
        self.assertEqual(body["total_amount"], "25.00")
        self.assertEqual(body["items"], [])

    def test_an_anonymous_topup_is_refused(self):
        anonymous = APIClient()
        response = anonymous.post(
            "/api/v1/shop/orders/topups/", {"amount": "25.00"}, format="json"
        )
        self.assertIn(response.status_code, (401, 403))

    def test_the_wallet_is_credited_only_after_the_payment_is_paid(self):
        response = self.client.post(
            "/api/v1/shop/orders/topups/",
            {"amount": "25.00", "currency": "USD"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="bot-topup-2",
        )
        order_id = response.json()["data"]["id"]
        order = Order.objects.get(pk=order_id)
        wallet = get_wallet(self.user)
        self.assertEqual(wallet.balance, Decimal("0.00"))  # nothing before payment

        started = self.client.post(
            "/api/v1/shop/payments/initiate/",
            {"order_id": order_id, "method": "telegram_stars"},
            format="json",
        )
        self.assertIn(started.status_code, (200, 201), started.content)
        payment = Payment.objects.get(order=order)

        confirmed = self.provider_client.post(
            "/api/v1/shop/payments/telegram/stars/confirm/",
            {
                "payment_id": str(payment.pk),
                "charge_id": "tg-topup-1",
                "total_amount": str(payment.charge_amount),
                "currency": "XTR",
            },
            format="json",
            HTTP_X_BOT_TOKEN=SETTINGS["SHOP_BOT_SERVICE_TOKEN"],
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.content)

        order.refresh_from_db()
        wallet.refresh_from_db()
        self.assertEqual(order.status, "paid")
        self.assertEqual(wallet.balance, Decimal("25.00"))
        deposit = WalletTransaction.objects.get(order=order, kind="deposit")
        self.assertEqual(deposit.amount, Decimal("25.00"))

    def test_an_order_that_is_empty_but_not_a_topup_is_never_credited(self):
        # An operator deleting every item from a paid order must not turn it into
        # free wallet money: only a real top-up claim may credit a wallet.
        order, _ = create_topup_order(
            user=self.user, amount=Decimal("25.00"), currency="USD", key="not-a-topup"
        )
        from shop.models import OrderIdempotency
        from shop_payments.services import _credit_wallet_for_topup

        OrderIdempotency.objects.filter(order=order).update(request_digest="0" * 64)
        Order.objects.filter(pk=order.pk).update(status="paid")
        order.refresh_from_db()

        _credit_wallet_for_topup(order)

        wallet = get_wallet(self.user)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, Decimal("0.00"))
        response = self.client.post(
            "/api/v1/shop/orders/topups/",
            {"amount": "25.00", "currency": "USD"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="bot-topup-3",
        )
        order_id = response.json()["data"]["id"]
        self.client.post(
            "/api/v1/shop/payments/initiate/",
            {"order_id": order_id, "method": "telegram_stars"},
            format="json",
        )
        payment = Payment.objects.get(order_id=order_id)
        body = {
            "payment_id": str(payment.pk),
            "charge_id": "tg-topup-2",
            "total_amount": str(payment.charge_amount),
            "currency": "XTR",
        }
        for _ in range(2):
            self.provider_client.post(
                "/api/v1/shop/payments/telegram/stars/confirm/",
                body,
                format="json",
                HTTP_X_BOT_TOKEN=SETTINGS["SHOP_BOT_SERVICE_TOKEN"],
            )
        wallet = get_wallet(self.user)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, Decimal("25.00"))
        self.assertEqual(WalletTransaction.objects.filter(kind="deposit").count(), 1)
