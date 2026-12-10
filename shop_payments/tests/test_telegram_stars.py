"""Telegram Stars: the bot creates the invoice, the backend owns the truth.

The customer can never reach the confirm endpoint; the bot can, with its service
token. Every number the bot reports is checked against the frozen quote.
"""

from decimal import Decimal

from django.core.cache import cache

from shop.models import Order
from shop_payments.models import Payment
from shop_payments.tests.base import PaymentIntegrationTestCase

SERVICE_TOKEN = "bot-service-token-for-tests-0123456789"
BOT_TOKEN = "8072933461:AA-test-bot-token-not-real-xyz"

SETTINGS = {
    "SHOP_PAYMENTS_ZARINPAL_ENABLED": False,
    "SHOP_FX_USD_IRT_TOMAN": "300000",
    "SHOP_FX_USD_IRT_MARGIN_PERCENT": "0",
    "SHOP_FX_STARS_PER_USD": "80",
    "TELEGRAM_SHOP_BOT_TOKEN": BOT_TOKEN,
    "SHOP_BOT_SERVICE_TOKEN": SERVICE_TOKEN,
}


class StarsTestCase(PaymentIntegrationTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        context = self.settings(**SETTINGS)
        context.enable()
        self.addCleanup(context.disable)

    def order(self, total="10.00", currency="USD", status="pending"):
        return Order.objects.create(
            user=self.user,
            total_amount=Decimal(total),
            currency=currency,
            status=status,
        )

    def start(self, order):
        return self.client.post(
            "/initiate/", {"order_id": str(order.pk), "method": "telegram_stars"},
            format="json",
        )

    def reserve(self):
        order = self.order()
        response = self.start(order)
        self.assertIn(response.status_code, (200, 201), response.content)
        return order, Payment.objects.get(order=order)

    def confirm(self, payment, *, charge_id="tg-charge-1", amount=None, currency="XTR",
                token=SERVICE_TOKEN):
        body = {
            "payment_id": str(payment.pk),
            "charge_id": charge_id,
            "total_amount": str(amount if amount is not None else payment.charge_amount),
        }
        if currency is not None:
            body["currency"] = currency
        headers = {"HTTP_X_BOT_TOKEN": token} if token is not None else {}
        return self.provider_client.post(
            "/telegram/stars/confirm/", body, format="json", **headers
        )


class StarsReservationTests(StarsTestCase):
    def test_reserving_freezes_the_star_amount(self):
        order, payment = self.reserve()
        self.assertEqual(payment.provider, "telegram_stars")
        # 10 USD x 80 stars/USD
        self.assertEqual(payment.charge_amount, Decimal("800"))
        self.assertEqual(payment.charge_currency, "XTR")
        self.assertEqual(payment.status, "pending")
        order.refresh_from_db()
        self.assertEqual(order.status, "payment_pending")
        # The order value is untouched and stays authoritative.
        self.assertEqual(payment.amount, Decimal("10.00"))
        self.assertEqual(payment.currency, "USD")

    def test_no_gateway_is_contacted(self):
        self.reserve()
        self.mock_post.assert_not_called()
        self.mock_get.assert_not_called()

    def test_response_asks_the_bot_to_create_an_invoice(self):
        order = self.order()
        response = self.start(order)
        data = response.json()["data"]
        self.assertTrue(data.get("invoice_required"))
        self.assertEqual(data.get("charge_amount"), "800")
        self.assertEqual(data.get("charge_currency"), "XTR")


class StarsConfirmTests(StarsTestCase):
    def test_a_correct_confirmation_pays_the_order_once(self):
        order, payment = self.reserve()
        response = self.confirm(payment)
        self.assertEqual(response.status_code, 200, response.content)

        order.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(order.status, "paid")
        self.assertEqual(payment.status, "paid")
        self.assertEqual(payment.reference, "tg-charge-1")

    def test_replay_is_idempotent(self):
        order, payment = self.reserve()
        self.confirm(payment)
        response = self.confirm(payment)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["data"]["status"], "paid")
        self.assertEqual(Payment.objects.filter(order=order).count(), 1)

    def test_a_wrong_amount_is_reconciled_never_paid(self):
        order, payment = self.reserve()
        response = self.confirm(payment, amount="100")
        self.assertEqual(response.status_code, 409, response.content)
        order.refresh_from_db()
        payment.refresh_from_db()
        self.assertNotEqual(order.status, "paid")
        self.assertEqual(payment.status, "reconcile")

    def test_a_wrong_currency_is_refused(self):
        order, payment = self.reserve()
        self.assertEqual(self.confirm(payment, currency="USD").status_code, 400)
        order.refresh_from_db()
        self.assertNotEqual(order.status, "paid")

    def test_charge_id_cannot_be_reused_for_another_payment(self):
        order1, payment1 = self.reserve()
        self.confirm(payment1, charge_id="same-id")
        order2 = self.order()
        self.start(order2)
        payment2 = Payment.objects.get(order=order2)
        response = self.confirm(payment2, charge_id="same-id")
        self.assertEqual(response.status_code, 409, response.content)
        order2.refresh_from_db()
        self.assertNotEqual(order2.status, "paid")

    def test_missing_charge_id_is_rejected(self):
        order, payment = self.reserve()
        self.assertEqual(self.confirm(payment, charge_id="").status_code, 400)

    def test_unknown_payment_is_404(self):
        import uuid

        response = self.provider_client.post(
            "/telegram/stars/confirm/",
            {"payment_id": str(uuid.uuid4()), "charge_id": "x", "total_amount": "1"},
            format="json",
            HTTP_X_BOT_TOKEN=SERVICE_TOKEN,
        )
        self.assertEqual(response.status_code, 404)


class StarsAuthorisationTests(StarsTestCase):
    def test_the_endpoint_refuses_without_the_bot_token(self):
        order, payment = self.reserve()
        for token in (None, "", "wrong-token", SERVICE_TOKEN[:-1]):
            with self.subTest(token=token):
                self.assertEqual(self.confirm(payment, token=token).status_code, 401)
        order.refresh_from_db()
        self.assertNotEqual(order.status, "paid")

    def test_a_customer_jwt_is_not_enough(self):
        order, payment = self.reserve()
        response = self.client.post(
            "/telegram/stars/confirm/",
            {"payment_id": str(payment.pk), "charge_id": "x", "total_amount": "800"},
            format="json",
        )
        self.assertEqual(response.status_code, 401)
        order.refresh_from_db()
        self.assertNotEqual(order.status, "paid")

    def test_the_method_is_not_offered_without_a_bot(self):
        with self.settings(TELEGRAM_SHOP_BOT_TOKEN=""):
            response = self.client.get(f"/methods/?order_id={self.order().pk}")
        by_name = {m["method"]: m for m in response.json()["data"]["methods"]}
        self.assertFalse(by_name["telegram_stars"]["enabled"])
