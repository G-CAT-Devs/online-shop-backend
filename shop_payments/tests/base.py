"""Black-box helpers for the payment integration contract.

Only the provider HTTP boundary is mocked; order and payment state is stored in
Django's test database.  The credentials and domains below are test fixtures.
"""

import hashlib
import hmac
import json
from decimal import Decimal
from unittest.mock import patch

import requests
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from shop.models import Order
from shop_payments.models import Payment

CALLBACK_URL = "https://merchant.testrealpay.com/api/v1/shop/payments/zarinpal/callback/"
IPN_URL = "https://merchant.testrealpay.com/api/v1/shop/payments/nowpayments/ipn/"
IPN_SECRET = "a-long-secure-ipn-secret-for-tests-123"
AUTHORITY = "A00000000000000000000000000000000001"

PACKPAY_CALLBACK_URL = "https://merchant.testrealpay.com/api/v1/shop/payments/packpay/callback/"
PACKPAY_CLIENT_ID = "test-client-id"
PACKPAY_CLIENT_SECRET = "test-client-secret-0123456789"
PACKPAY_REFRESH_TOKEN = "test-refresh-token"
PACKPAY_REFERENCE = "1558433324"


@override_settings(
    ROOT_URLCONF="shop_payments.urls",
    SHOP_PAYMENTS_ZARINPAL_ENABLED=True,
    SHOP_PAYMENTS_ZARINPAL_MERCHANT_ID="7aa29d61-273f-4414-b78e-5015c2185420",
    SHOP_PAYMENTS_ZARINPAL_CALLBACK_URL=CALLBACK_URL,
    SHOP_PAYMENTS_NOWPAYMENTS_ENABLED=True,
    SHOP_PAYMENTS_NOWPAYMENTS_AUTO_SETTLE_APPROVED=True,
    SHOP_PAYMENTS_NOWPAYMENTS_API_KEY="np_realistic_test_key_0123456789abcdef",
    SHOP_PAYMENTS_NOWPAYMENTS_IPN_SECRET=IPN_SECRET,
    SHOP_PAYMENTS_NOWPAYMENTS_IPN_URL=IPN_URL,
    SHOP_PAYMENTS_NOWPAYMENTS_PAY_CURRENCY="usdttrc20",
)
class PaymentIntegrationTestCase(TestCase):
    """Test a provider callback without authenticating it as a shop customer."""

    def setUp(self):
        super().setUp()
        # The PackPay access token is cached; a cached token from another test
        # would hide the token request under test.
        cache.clear()
        self.user = get_user_model().objects.create_user(username="payment-owner")
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.provider_client = APIClient()

        # Any unexpected request fails locally rather than contacting a provider.
        post_patcher = patch("shop_payments.gateways.requests.post")
        get_patcher = patch("shop_payments.gateways.requests.get")
        self.mock_post = post_patcher.start()
        self.addCleanup(post_patcher.stop)
        self.mock_get = get_patcher.start()
        self.addCleanup(get_patcher.stop)
        self.mock_post.side_effect = AssertionError("Unexpected provider POST")
        self.mock_get.side_effect = AssertionError("Unexpected provider GET")

    def make_order(self, *, currency="USD", status="pending", user=None):
        return Order.objects.create(
            user=user or self.user,
            total_amount=Decimal("10.00"),
            currency=currency,
            status=status,
        )

    @staticmethod
    def provider_response(payload, status_code=200):
        # A real requests.Response also exercises raise_for_status() and .ok.
        response = requests.Response()
        response.status_code = status_code
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(payload).encode("utf-8")
        return response

    def initiate(self, order):
        return self.client.post("/initiate/", {"order_id": str(order.pk)}, format="json")

    def pending_now_payload(self, order):
        return {
            "payment_id": 10001,
            "order_id": str(order.pk),
            # The numerical value is 10.00; an integer also canonicalizes the
            # same way in Python's json.dumps and JS JSON.stringify.
            "price_amount": 10,
            "price_currency": "usd",
            "payment_status": "waiting",
            "pay_amount": "10",
            "pay_currency": "usdttrc20",
            "pay_address": "wallet",
            "actually_paid": "0",
        }

    def finished_now_payload(self, order):
        payload = self.pending_now_payload(order)
        payload.update(payment_status="finished", actually_paid="10", actually_paid_at_fiat="10.00")
        return payload

    def start_now(self, order):
        self.mock_post.side_effect = None
        self.mock_post.return_value = self.provider_response(self.pending_now_payload(order))
        response = self.initiate(order)
        self.assertIn(response.status_code, (200, 201), response.content)
        order.refresh_from_db()
        self.assertEqual(order.status, "payment_pending")
        payment = Payment.objects.get(order=order)
        self.assertEqual(str(payment.provider_payment_id), "10001")
        return payment

    def start_zarinpal(self, order, authority=AUTHORITY):
        self.mock_post.side_effect = None
        self.mock_post.return_value = self.provider_response(
            {"data": {"code": 100, "authority": authority}}
        )
        response = self.initiate(order)
        self.assertIn(response.status_code, (200, 201), response.content)
        order.refresh_from_db()
        self.assertEqual(order.status, "payment_pending")
        payment = Payment.objects.get(order=order)
        self.assertEqual(payment.provider_payment_id, authority)
        return payment

    @staticmethod
    def signature(payload):
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hmac.new(IPN_SECRET.encode(), canonical.encode("utf-8"), hashlib.sha512).hexdigest()

    def send_ipn(self, payload, signature=None):
        headers = {}
        if signature is not None:
            headers["HTTP_X_NOWPAYMENTS_SIG"] = signature
        return self.provider_client.post("/nowpayments/ipn/", payload, format="json", **headers)

    def assert_order_unpaid(self, order, payment):
        order.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(order.status, "payment_pending")
        self.assertNotEqual(payment.status, "paid")
        self.assertEqual(Payment.objects.filter(order=order).count(), 1)
