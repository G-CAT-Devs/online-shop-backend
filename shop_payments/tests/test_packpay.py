"""PackPay contract tests.

Only the provider HTTP boundary is mocked. The reference code, the exact rial
amount and the payment state are checked against the real database.

Observed provider behaviour (probed 2026-12-06):
  token 200  -> {"access_token": ..., "expires_in": 86361, "refresh_token": <same>}
  purchase   -> {"status":"0","message":"successful","reference_code":"..."}
  verify unpaid -> HTTP 400 {"status":"SVC110","message":"خرید ناموفق بود"}
  bad token     -> HTTP 401 {"status":"401","message":"دسترسی نامعتبر"}

The success payload of ``verify`` has never been observed (it needs a real bank
charge), so the tests below pin down only what is provable and the code fails
closed on anything else.
"""

from decimal import Decimal

from shop_payments.models import Payment
from shop_payments.tests.base import (
    PACKPAY_CALLBACK_URL,
    PACKPAY_CLIENT_ID,
    PACKPAY_CLIENT_SECRET,
    PACKPAY_REFERENCE,
    PACKPAY_REFRESH_TOKEN,
    PaymentIntegrationTestCase,
)


class PackPayTestCase(PaymentIntegrationTestCase):
    """PackPay tests run with ZarinPal disabled, so an IRT order routes here.

    Until the client can choose a method, registry order decides: ZarinPal is
    first. These tests remove it so they exercise PackPay deterministically.
    """

    def setUp(self):
        super().setUp()
        # PackPay configured, ZarinPal off, so an IRT order routes here
        # deterministically until the client can choose a method.
        context = self.settings(
            SHOP_PAYMENTS_PACKPAY_ENABLED=True,
            SHOP_PAYMENTS_PACKPAY_CLIENT_ID=PACKPAY_CLIENT_ID,
            SHOP_PAYMENTS_PACKPAY_CLIENT_SECRET=PACKPAY_CLIENT_SECRET,
            SHOP_PAYMENTS_PACKPAY_REFRESH_TOKEN=PACKPAY_REFRESH_TOKEN,
            SHOP_PAYMENTS_PACKPAY_CALLBACK_URL=PACKPAY_CALLBACK_URL,
            SHOP_PAYMENTS_ZARINPAL_ENABLED=False,
        )
        context.enable()
        self.addCleanup(context.disable)


class PackPayTests(PackPayTestCase):
    def make_irt_order(self, amount="1000.00", **kwargs):
        order = self.make_order(currency="IRT", **kwargs)
        order.total_amount = Decimal(amount)
        order.save(update_fields=["total_amount"])
        return order

    # --- provider stubs ------------------------------------------------------
    def token_ok(self, refresh_token=PACKPAY_REFRESH_TOKEN):
        return self.provider_response(
            {"access_token": "access-token", "expires_in": 80000, "refresh_token": refresh_token}
        )

    def route(self, *, purchase=None, verify=None, verify_status=200, token=None):
        def side_effect(url, **kwargs):
            if "/oauth/token" in url:
                return token if token is not None else self.token_ok()
            if "/purchase/verify" in url:
                return self.provider_response(
                    verify if verify is not None else {"status": "0"}, verify_status
                )
            if "/api/v2/purchase" in url:
                return self.provider_response(
                    purchase
                    if purchase is not None
                    else {"status": "0", "message": "successful", "reference_code": PACKPAY_REFERENCE}
                )
            raise AssertionError(f"Unexpected provider POST {url}")

        self.mock_post.side_effect = side_effect

    # --- initiation ----------------------------------------------------------
    def test_initiation_sends_rials_and_returns_bank_url(self):
        order = self.make_irt_order("1000.00")  # 1000 toman
        self.route()
        response = self.initiate(order)
        self.assertIn(response.status_code, (200, 201), response.content)

        order.refresh_from_db()
        self.assertEqual(order.status, "payment_pending")
        payment = Payment.objects.get(order=order)
        self.assertEqual(payment.provider, "packpay")
        self.assertEqual(payment.provider_payment_id, PACKPAY_REFERENCE)

        purchase_call = [
            c for c in self.mock_post.call_args_list if "/api/v2/purchase" in c.args[0]
        ][0]
        self.assertEqual(purchase_call.kwargs["params"]["amount"], 10000)  # rials
        self.assertEqual(purchase_call.kwargs["params"]["callback_url"],
                         "https://merchant.testrealpay.com/api/v1/shop/payments/packpay/callback/")

        data = response.json()["data"]
        self.assertIn(PACKPAY_REFERENCE, data["payment_url"])
        self.assertIn("dashboard.packpay.ir", data["payment_url"])

    def test_access_token_is_cached_between_calls(self):
        self.route()
        self.initiate(self.make_irt_order())
        self.initiate(self.make_irt_order())
        token_calls = [c for c in self.mock_post.call_args_list if "/oauth/token" in c.args[0]]
        self.assertEqual(len(token_calls), 1, "the second payment must reuse the cached token")

    def test_a_rotated_refresh_token_fails_closed(self):
        order = self.make_irt_order()
        self.route(token=self.token_ok(refresh_token="a-different-token"))
        response = self.initiate(order)
        # The create call is uncertain -> the order is held for reconciliation.
        self.assertEqual(response.status_code, 503, response.content)
        payment = Payment.objects.get(order=order)
        self.assertEqual(payment.status, "reconcile")

    def test_bad_provider_status_is_not_treated_as_success(self):
        order = self.make_irt_order()
        self.route(purchase={"status": "400", "message": "invalid"})
        response = self.initiate(order)
        self.assertEqual(response.status_code, 503, response.content)
        self.assertEqual(Payment.objects.get(order=order).status, "reconcile")

    def test_malformed_reference_code_is_rejected(self):
        order = self.make_irt_order()
        self.route(purchase={"status": "0", "reference_code": "12; DROP TABLE"})
        self.initiate(order)
        self.assertEqual(Payment.objects.get(order=order).status, "reconcile")

    # --- callback ------------------------------------------------------------
    def start(self):
        order = self.make_irt_order()
        self.route()
        self.initiate(order)
        return order, Payment.objects.get(order=order)

    def callback(self, reference=PACKPAY_REFERENCE):
        return self.provider_client.get(f"/packpay/callback/?reference_code={reference}")

    def test_callback_marks_the_order_paid_once(self):
        order, payment = self.start()
        self.route(verify={"status": "0", "ref_id": "998877"})
        response = self.callback()
        self.assertEqual(response.status_code, 200, response.content)

        order.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(order.status, "paid")
        self.assertEqual(payment.status, "paid")
        self.assertEqual(payment.reference, "998877")

    def test_replayed_callback_is_idempotent(self):
        order, payment = self.start()
        self.route(verify={"status": "0"})
        self.callback()
        self.mock_post.reset_mock()
        self.route(verify={"status": "0"})
        response = self.callback()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["data"]["status"], "paid")
        self.assertEqual(Payment.objects.filter(order=order).count(), 1)

    def test_rejected_purchase_leaves_the_payment_retryable(self):
        order, payment = self.start()
        self.route(
            verify={"status": "SVC110", "message": "خرید ناموفق بود"}, verify_status=400
        )
        response = self.callback()
        self.assertEqual(response.status_code, 400, response.content)

        order.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(order.status, "payment_pending")
        self.assertEqual(payment.status, "pending")

    def test_uncertain_verify_is_reconciled_not_paid(self):
        order, payment = self.start()
        self.mock_post.side_effect = __import__("requests").RequestException("timeout")
        response = self.callback()
        self.assertEqual(response.status_code, 503, response.content)
        order.refresh_from_db()
        payment.refresh_from_db()
        self.assertNotEqual(order.status, "paid")
        self.assertEqual(payment.status, "reconcile")

    def test_unknown_reference_is_404(self):
        self.start()
        self.assertEqual(self.callback("000000").status_code, 404)

    def test_non_numeric_reference_is_400(self):
        self.start()
        self.assertEqual(self.callback("abc").status_code, 400)

    def test_verify_amount_mismatch_is_not_accepted(self):
        order, payment = self.start()
        # 1000 toman = 10000 rials; the provider claims 5000.
        self.route(verify={"status": "0", "amount": 5000})
        response = self.callback()
        self.assertEqual(response.status_code, 503, response.content)
        order.refresh_from_db()
        self.assertNotEqual(order.status, "paid")
        self.assertEqual(Payment.objects.get(order=order).status, "reconcile")

    def test_verify_amount_match_is_accepted(self):
        order, payment = self.start()
        self.route(verify={"status": "0", "amount": 10000})
        self.assertEqual(self.callback().status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.status, "paid")


class PackPayConfigurationTests(PackPayTestCase):
    """A gateway must refuse quietly when it is not configured."""

    def test_disabled_gateway_is_503_and_no_http_call(self):
        order = self.make_order(currency="IRT")
        with self.settings(SHOP_PAYMENTS_PACKPAY_ENABLED=False):
            response = self.initiate(order)
        self.assertEqual(response.status_code, 503, response.content)
        self.mock_post.assert_not_called()
        self.assertEqual(Payment.objects.filter(order=order).count(), 0)

    def test_placeholder_credential_is_refused(self):
        order = self.make_order(currency="IRT")
        with self.settings(SHOP_PAYMENTS_PACKPAY_CLIENT_SECRET="change-me-please-0000"):
            response = self.initiate(order)
        self.assertEqual(response.status_code, 503, response.content)
        self.mock_post.assert_not_called()
