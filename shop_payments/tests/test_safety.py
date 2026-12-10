import hashlib
import hmac
from decimal import Decimal
from unittest import skipUnless

from django.db import connection, connections
from django.test import SimpleTestCase, TransactionTestCase, override_settings

from shop.models import Order
from shop_payments import security
from shop_payments.models import Payment

from .base import PaymentIntegrationTestCase


class ConfigurationSafetyTests(PaymentIntegrationTestCase):
    @override_settings(SHOP_PAYMENTS_NOWPAYMENTS_ENABLED=False)
    def test_gateway_disabled_leaves_order_pending(self):
        order = self.make_order()
        response = self.initiate(order)
        self.assertEqual(response.status_code, 503)
        order.refresh_from_db()
        self.assertEqual(order.status, "pending")
        self.mock_post.assert_not_called()
        self.assertFalse(Payment.objects.filter(order=order).exists())

    @override_settings(SHOP_PAYMENTS_NOWPAYMENTS_API_KEY="your-key-here")
    def test_placeholder_credentials_do_not_send_request(self):
        order = self.make_order()
        self.assertEqual(self.initiate(order).status_code, 503)
        self.mock_post.assert_not_called()
        order.refresh_from_db()
        self.assertEqual(order.status, "pending")

    @override_settings(SHOP_PAYMENTS_NOWPAYMENTS_IPN_URL="https://example.com/callback/")
    def test_placeholder_callback_does_not_send_request(self):
        order = self.make_order()
        self.assertEqual(self.initiate(order).status_code, 503)
        self.mock_post.assert_not_called()
        order.refresh_from_db()
        self.assertEqual(order.status, "pending")

    def test_frontend_cannot_set_price_or_status(self):
        order = self.make_order()
        response = self.client.post(
            "/initiate/",
            {"order_id": str(order.pk), "amount": "0.01", "status": "paid"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        order.refresh_from_db()
        self.assertEqual(order.total_amount, Decimal("10"))
        self.assertEqual(order.status, "pending")
        self.mock_post.assert_not_called()

    def test_request_uses_timeout_tls_and_no_redirects(self):
        self.start_now(self.make_order())
        kwargs = self.mock_post.call_args.kwargs
        self.assertEqual(kwargs["timeout"], (3.05, 8))
        self.assertIs(kwargs["verify"], True)
        self.assertIs(kwargs["allow_redirects"], False)
        self.assertTrue(self.mock_post.call_args.args[0].startswith("https://api.nowpayments.io/"))


class IPNCanonicalizationTests(SimpleTestCase):
    secret = "test-secret-to-check-canonicalization"

    def sign(self, text):
        return hmac.new(self.secret.encode(), text.encode(), hashlib.sha512).hexdigest()

    def test_official_javascript_sorted_signature_semantics(self):
        # JSON.stringify(sortObjectDeep) semantics: recursive sort and integer-valued float.
        body = b'{"z":10.0,"a":{"y":1,"x":"ok"},"arr":[{"b":2,"a":1}]}'
        canonical = '{"a":{"x":"ok","y":1},"arr":[{"a":1,"b":2}],"z":10}'
        parsed = security.verify_ipn(body, self.sign(canonical), self.secret)
        self.assertEqual(parsed["z"], 10.0)

    def test_reject_duplicate_keys_nonfinite_and_oversized(self):
        for body in (b'{"a":1,"a":2}', b'{"a":NaN}', b"x" * 65537):
            with self.subTest(body=body[:32]):
                with self.assertRaises(ValueError):
                    security.verify_ipn(body, "0" * 128, self.secret)

    def test_json_number_serialization(self):
        self.assertEqual(security.canonical_json(1.0), "1")
        self.assertEqual(security.canonical_json(1e-6), "0.000001")
        self.assertEqual(security.canonical_json(1e-7), "1e-7")
        self.assertEqual(security.canonical_json(1e21), "1e+21")


@skipUnless(connection.vendor == "postgresql", "requires PostgreSQL row-level locks")
class PaymentConcurrencyTests(TransactionTestCase):
    """Simultaneous initiation must issue at most one external create call."""

    def tearDown(self):
        # Worker threads close their own connections; make sure the shared
        # wrapper is reset so later TestCases on PostgreSQL start connected.
        connections.close_all()
        super().tearDown()

    def test_concurrent_initiation_claims_only_once(self):
        import dataclasses
        import threading
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import patch

        from django.contrib.auth import get_user_model
        from django.test import override_settings

        from shop_payments import registry, services

        user = get_user_model().objects.create_user(username="race-owner")
        order = Order.objects.create(user=user, currency="USD", total_amount=Decimal("10"))
        gate = threading.Event()
        entered = threading.Event()
        calls = []

        def create(payment, config):
            calls.append(payment.pk)
            entered.set()
            if not gate.wait(5):
                raise AssertionError("race fixture timed out")
            return {
                "provider_payment_id": "10",
                "pay_amount": "10",
                "pay_currency": "btc",
                "pay_address": "wallet",
                "pay_extra_id": "",
            }

        def invoke():
            try:
                fresh_user = get_user_model().objects.get(pk=user.pk)
                return services.initiate(fresh_user, order.pk)
            except services.PaymentError as exc:
                return exc.code
            finally:
                connections.close_all()

        with (
            override_settings(
                SHOP_PAYMENTS_NOWPAYMENTS_ENABLED=True,
                SHOP_PAYMENTS_NOWPAYMENTS_API_KEY="realistic-api-key-for-testing",
                SHOP_PAYMENTS_NOWPAYMENTS_IPN_SECRET="strong-test-ipn-secret-for-race-123",
                SHOP_PAYMENTS_NOWPAYMENTS_IPN_URL="https://merchant.testrealpay.com/ipn/",
                SHOP_PAYMENTS_NOWPAYMENTS_PAY_CURRENCY="btc",
            ),
            # Patch the registry entry, not gateways.create_nowpayments: the
            # registry captured the function at import time, so patching the
            # module attribute would leave the real gateway in the call path.
            patch.dict(
                registry.GATEWAYS,
                {
                    "nowpayments": dataclasses.replace(
                        registry.GATEWAYS["nowpayments"], create=create
                    )
                },
            ),
        ):
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(invoke)
                try:
                    self.assertTrue(entered.wait(5))
                    second = pool.submit(invoke)
                    self.assertEqual(second.result(timeout=5), 409)
                finally:
                    gate.set()
                first.result(timeout=5)
        # Worker threads closed their connections; the tearDown resets the
        # shared wrapper so following TestCases on PostgreSQL are not left with
        # a closed one.
        self.assertEqual(len(calls), 1)
        self.assertEqual(Payment.objects.filter(order=order).count(), 1)
        order.refresh_from_db()
        self.assertEqual(order.status, "payment_pending")
