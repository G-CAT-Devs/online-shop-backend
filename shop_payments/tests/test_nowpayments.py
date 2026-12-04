"""NOWPayments initiation, signed IPNs, and independent verification."""

from decimal import Decimal
from uuid import uuid4

import requests
from django.test import override_settings

from shop_payments.models import Payment, PaymentAudit

from .base import IPN_URL, PaymentIntegrationTestCase


class NowPaymentsInitiationTests(PaymentIntegrationTestCase):
    def test_create_payment_posts_order_snapshot_and_is_idempotent(self):
        order = self.make_order()
        payment = self.start_now(order)

        self.mock_post.assert_called_once()
        args, kwargs = self.mock_post.call_args
        self.assertTrue(args[0].rstrip("/").endswith("/v1/payment"), args[0])
        body = kwargs["json"]
        self.assertEqual(Decimal(str(body["price_amount"])), Decimal("10.00"))
        self.assertEqual(body["price_currency"].lower(), "usd")
        self.assertEqual(body["pay_currency"].lower(), "usdttrc20")
        self.assertEqual(body["order_id"], str(order.pk))
        self.assertEqual(body["ipn_callback_url"], IPN_URL)
        self.assertNotEqual(payment.status, "paid")

        second = self.initiate(order)
        self.assertEqual(second.status_code, 200, second.content)
        self.assertEqual(self.mock_post.call_count, 1)
        self.assertEqual(Payment.objects.filter(order=order).count(), 1)
        order.refresh_from_db()
        self.assertEqual(order.status, "payment_pending")

    def test_post_http_failure_and_timeout_are_ambiguous_and_block_retry(self):
        # A timeout or upstream error can still have created a remote payment.
        cases = (
            ("http-503", self.provider_response({"message": "unavailable"}, 503)),
            ("timeout", requests.Timeout("provider timed out")),
        )
        for name, result in cases:
            with self.subTest(case=name):
                order = self.make_order()
                self.mock_post.reset_mock()
                if isinstance(result, Exception):
                    self.mock_post.side_effect = result
                else:
                    self.mock_post.side_effect = None
                    self.mock_post.return_value = result

                first = self.initiate(order)
                self.assertEqual(first.status_code, 503, first.content)
                order.refresh_from_db()
                self.assertEqual(order.status, "payment_pending")
                self.assertEqual(self.mock_post.call_count, 1)

                second = self.initiate(order)
                self.assertNotIn(second.status_code, (200, 201), second.content)
                self.assertEqual(self.mock_post.call_count, 1)
                order.refresh_from_db()
                self.assertEqual(order.status, "payment_pending")

    def test_order_ownership_is_enforced_before_provider_call(self):
        other_user = type(self.user).objects.create_user(username="another-owner")
        order = self.make_order(user=other_user)
        response = self.initiate(order)
        self.assertEqual(response.status_code, 404, response.content)
        self.mock_post.assert_not_called()
        order.refresh_from_db()
        self.assertEqual(order.status, "pending")
        self.assertFalse(Payment.objects.filter(order=order).exists())

    def test_cancelled_order_cannot_be_initiated(self):
        order = self.make_order(status="cancelled")
        response = self.initiate(order)
        self.assertEqual(response.status_code, 409, response.content)
        self.mock_post.assert_not_called()
        order.refresh_from_db()
        self.assertEqual(order.status, "cancelled")

    def test_unauthenticated_initiation_is_rejected(self):
        order = self.make_order()
        response = self.provider_client.post(
            "/initiate/", {"order_id": str(order.pk)}, format="json"
        )
        self.assertIn(response.status_code, (401, 403), response.content)
        self.mock_post.assert_not_called()
        order.refresh_from_db()
        self.assertEqual(order.status, "pending")


class NowPaymentsIPNTests(PaymentIntegrationTestCase):
    def setUp(self):
        super().setUp()
        self.order = self.make_order()
        self.payment = self.start_now(self.order)
        self.finished = self.finished_now_payload(self.order)
        self.mock_get.side_effect = None
        self.mock_get.return_value = self.provider_response(self.finished)

    def test_valid_signed_finished_ipn_requires_provider_get_and_is_idempotent(self):
        response = self.send_ipn(self.finished, self.signature(self.finished))
        self.assertIn(response.status_code, (200, 201, 202, 204), response.content)
        self.mock_get.assert_called_once()
        args, _ = self.mock_get.call_args
        self.assertTrue(args[0].rstrip("/").endswith("/v1/payment/10001"), args[0])
        self.order.refresh_from_db()
        self.payment.refresh_from_db()
        self.assertEqual(self.order.status, "paid")
        self.assertEqual(self.payment.status, "paid")
        self.assertTrue(PaymentAudit.objects.filter(payment=self.payment).exists())
        reference = self.payment.reference

        replay = self.send_ipn(self.finished, self.signature(self.finished))
        self.assertIn(replay.status_code, (200, 201, 202, 204), replay.content)
        self.order.refresh_from_db()
        self.payment.refresh_from_db()
        self.assertEqual(self.order.status, "paid")
        self.assertEqual(self.payment.status, "paid")
        self.assertEqual(self.payment.reference, reference)
        self.assertEqual(Payment.objects.filter(order=self.order).count(), 1)

    def test_missing_and_forged_signature_never_trigger_verification(self):
        for name, signature in (("missing", None), ("forged", "0" * 128)):
            with self.subTest(case=name):
                response = self.send_ipn(self.finished, signature)
                self.assertIn(response.status_code, (400, 401, 403), response.content)
                self.assert_order_unpaid(self.order, self.payment)
                self.mock_get.assert_not_called()

    def test_mismatched_signed_ipn_fields_cannot_mark_order_paid(self):
        mismatches = {
            "order_id": str(uuid4()),
            "payment_id": 10002,
            "price_amount": 9.99,
            "price_currency": "eur",
            "pay_currency": "btc",
            "pay_amount": "9",
            "actually_paid": "9",
            "payment_status": "confirming",
        }
        for field, value in mismatches.items():
            with self.subTest(field=field, value=value):
                payload = dict(self.finished, **{field: value})
                # The independently queried provider still returns the real payment.
                self.send_ipn(payload, self.signature(payload))
                self.assert_order_unpaid(self.order, self.payment)

    def test_partial_or_overpaid_crypto_amount_is_not_accepted_as_exact(self):
        for paid in ("9.9999", "10.0001"):
            with self.subTest(actually_paid=paid):
                payload = dict(self.finished, actually_paid=paid)
                self.mock_get.return_value = self.provider_response(payload)
                self.send_ipn(payload, self.signature(payload))
                self.assert_order_unpaid(self.order, self.payment)

    def test_unverified_or_wrong_fiat_settlement_fails_closed(self):
        # Conservative provider assumption agreed for these tests: even an exact
        # crypto quantity must report the original fiat value on IPN and GET.
        for fiat in (None, "9.99", "10.01"):
            with self.subTest(actually_paid_at_fiat=fiat):
                payload = dict(self.finished)
                if fiat is None:
                    del payload["actually_paid_at_fiat"]
                else:
                    payload["actually_paid_at_fiat"] = fiat
                self.mock_get.return_value = self.provider_response(payload)
                self.send_ipn(payload, self.signature(payload))
                self.assert_order_unpaid(self.order, self.payment)

    def test_independent_get_mismatch_cannot_mark_order_paid(self):
        mismatches = {
            "order_id": str(uuid4()),
            "payment_id": 10002,
            "price_amount": 9.99,
            "price_currency": "eur",
            "pay_currency": "btc",
            "pay_amount": "9",
            "actually_paid": "9",
            "actually_paid_at_fiat": "9.99",
            "payment_status": "waiting",
        }
        for field, value in mismatches.items():
            with self.subTest(field=field, value=value):
                provider_result = dict(self.finished, **{field: value})
                self.mock_get.reset_mock()
                self.mock_get.return_value = self.provider_response(provider_result)
                self.send_ipn(self.finished, self.signature(self.finished))
                self.mock_get.assert_called_once()
                self.assert_order_unpaid(self.order, self.payment)

    def test_provider_get_http_failure_or_timeout_leaves_payment_pending(self):
        cases = (
            ("http-503", self.provider_response({"message": "unavailable"}, 503)),
            ("timeout", requests.Timeout("provider timed out")),
        )
        for name, result in cases:
            with self.subTest(case=name):
                self.mock_get.reset_mock()
                if isinstance(result, Exception):
                    self.mock_get.side_effect = result
                else:
                    self.mock_get.side_effect = None
                    self.mock_get.return_value = result
                response = self.send_ipn(self.finished, self.signature(self.finished))
                self.assertEqual(response.status_code, 503, response.content)
                self.mock_get.assert_called_once()
                self.assert_order_unpaid(self.order, self.payment)

    @override_settings(SHOP_PAYMENTS_NOWPAYMENTS_AUTO_SETTLE_APPROVED=False)
    def test_fiat_valuation_requires_explicit_auto_settle_approval(self):
        self.send_ipn(self.finished, self.signature(self.finished))
        self.assert_order_unpaid(self.order, self.payment)
        retry = self.initiate(self.order)
        self.assertEqual(self.mock_post.call_count, 1)
        self.assertNotEqual(retry.status_code, 201)
        self.assert_order_unpaid(self.order, self.payment)

    def test_signed_modified_replay_cannot_replace_the_original_payment(self):
        self.send_ipn(self.finished, self.signature(self.finished))
        self.order.refresh_from_db()
        self.payment.refresh_from_db()
        self.assertEqual(self.order.status, "paid")
        before = (self.payment.pk, self.payment.provider_payment_id, self.payment.reference)

        forged_replay = dict(self.finished, payment_id=10002, pay_currency="btc")
        self.send_ipn(forged_replay, self.signature(forged_replay))
        self.order.refresh_from_db()
        self.payment.refresh_from_db()
        self.assertEqual(self.order.status, "paid")
        self.assertEqual(self.payment.status, "paid")
        self.assertEqual(
            (self.payment.pk, self.payment.provider_payment_id, self.payment.reference), before
        )
        self.assertEqual(Payment.objects.filter(order=self.order).count(), 1)
