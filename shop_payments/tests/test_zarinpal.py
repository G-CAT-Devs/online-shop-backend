"""ZarinPal payment initiation and unauthenticated callback verification."""

from decimal import Decimal

import requests
from django.contrib.auth import get_user_model

from shop_payments.models import Payment, PaymentAudit

from .base import AUTHORITY, CALLBACK_URL, PaymentIntegrationTestCase


class ZarinpalTests(PaymentIntegrationTestCase):
    def setUp(self):
        super().setUp()
        self.order = self.make_order(currency="IRT")

    def callback(self, authority=AUTHORITY, status="OK"):
        return self.provider_client.get(
            "/zarinpal/callback/", {"Authority": authority, "Status": status}
        )

    def test_initiation_converts_irt_to_rial_and_deduplicates(self):
        payment = self.start_zarinpal(self.order)
        self.mock_post.assert_called_once()
        args, kwargs = self.mock_post.call_args
        self.assertTrue(args[0].endswith("/request.json"), args[0])
        body = kwargs["json"]
        self.assertEqual(body["merchant_id"], "7aa29d61-273f-4414-b78e-5015c2185420")
        self.assertEqual(Decimal(str(body["amount"])), Decimal("100"))
        self.assertEqual(body["currency"], "IRR")
        self.assertEqual(body["callback_url"], CALLBACK_URL)
        self.assertNotEqual(payment.status, "paid")

        second = self.initiate(self.order)
        self.assertEqual(second.status_code, 200, second.content)
        self.mock_post.assert_called_once()
        self.assertEqual(Payment.objects.filter(order=self.order).count(), 1)

    def test_code_100_or_101_marks_paid_and_replay_stores_one_reference(self):
        # Code 101 means the provider has already verified the transaction.
        for code in (100, 101):
            with self.subTest(provider_code=code):
                order = self.make_order(currency="IRT")
                authority = f"A{code:035d}"
                payment = self.start_zarinpal(order, authority=authority)
                self.mock_post.reset_mock()
                self.mock_post.return_value = self.provider_response(
                    {"data": {"code": code, "ref_id": 123}}
                )
                response = self.callback(authority=authority)
                self.assertIn(
                    response.status_code, (200, 201, 202, 204, 302, 303), response.content
                )
                self.mock_post.assert_called_once()
                args, kwargs = self.mock_post.call_args
                self.assertTrue(args[0].endswith("/verify.json"), args[0])
                body = kwargs["json"]
                self.assertEqual(body["merchant_id"], "7aa29d61-273f-4414-b78e-5015c2185420")
                self.assertEqual(body["authority"], authority)
                self.assertEqual(Decimal(str(body["amount"])), Decimal("100"))
                order.refresh_from_db()
                payment.refresh_from_db()
                self.assertEqual(order.status, "paid")
                self.assertEqual(payment.status, "paid")
                self.assertEqual(str(payment.reference), "123")
                self.assertTrue(PaymentAudit.objects.filter(payment=payment).exists())

                # If an idempotent replay re-verifies, it cannot overwrite the
                # trusted reference with one from an inconsistent response.
                self.mock_post.return_value = self.provider_response(
                    {"data": {"code": 101, "ref_id": 999}}
                )
                self.callback(authority=authority)
                order.refresh_from_db()
                payment.refresh_from_db()
                self.assertEqual(order.status, "paid")
                self.assertEqual(payment.status, "paid")
                self.assertEqual(str(payment.reference), "123")
                self.assertEqual(Payment.objects.filter(order=order).count(), 1)
                self.assertEqual(
                    Payment.objects.filter(order=order, reference=payment.reference).count(), 1
                )

    def test_not_ok_callback_never_verifies_or_marks_paid(self):
        payment = self.start_zarinpal(self.order)
        self.mock_post.reset_mock()
        self.callback(status="NOK")
        self.mock_post.assert_not_called()
        self.order.refresh_from_db()
        payment.refresh_from_db()
        self.assertNotEqual(self.order.status, "paid")
        self.assertNotEqual(payment.status, "paid")
        self.assertFalse(payment.reference)

    def test_verification_rejection_never_marks_paid(self):
        payment = self.start_zarinpal(self.order)
        self.mock_post.reset_mock()
        self.mock_post.return_value = self.provider_response({"data": {"code": -51}})
        self.callback()
        self.mock_post.assert_called_once()
        self.order.refresh_from_db()
        payment.refresh_from_db()
        self.assertNotEqual(self.order.status, "paid")
        self.assertNotEqual(payment.status, "paid")
        self.assertFalse(payment.reference)

    def test_verification_http_failure_or_timeout_does_not_mark_paid(self):
        payment = self.start_zarinpal(self.order)
        cases = (
            ("http-503", self.provider_response({"message": "unavailable"}, 503)),
            ("timeout", requests.Timeout("provider timed out")),
        )
        for name, result in cases:
            with self.subTest(case=name):
                self.mock_post.reset_mock()
                if isinstance(result, Exception):
                    self.mock_post.side_effect = result
                else:
                    self.mock_post.side_effect = None
                    self.mock_post.return_value = result
                response = self.callback()
                self.assertEqual(response.status_code, 503, response.content)
                self.mock_post.assert_called_once()
                self.assert_order_unpaid(self.order, payment)

    def test_other_users_order_is_hidden(self):
        other = get_user_model().objects.create_user(username="zarinpal-other")
        order = self.make_order(currency="IRT", user=other)
        response = self.initiate(order)
        self.assertEqual(response.status_code, 404, response.content)
        self.mock_post.assert_not_called()
        order.refresh_from_db()
        self.assertEqual(order.status, "pending")

    def test_cancelled_order_cannot_be_initiated(self):
        order = self.make_order(currency="IRT", status="cancelled")
        response = self.initiate(order)
        self.assertEqual(response.status_code, 409, response.content)
        self.mock_post.assert_not_called()
        order.refresh_from_db()
        self.assertEqual(order.status, "cancelled")

    def test_unknown_authority_cannot_verify_any_payment(self):
        payment = self.start_zarinpal(self.order)
        self.mock_post.reset_mock()
        self.callback(authority="A0000000000000000000000000000000002")
        self.mock_post.assert_not_called()
        self.assert_order_unpaid(self.order, payment)
