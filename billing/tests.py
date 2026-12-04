import io
from contextlib import redirect_stderr, redirect_stdout
from unittest import TestCase
from unittest.mock import Mock, patch

import requests

from billing.payment_gateways.nowpayment import GATEWAY_ERROR, NowPaymentsClient
from billing.payment_gateways.zarinpal import ZP_API_STARTPAY, ZarinpalClient

SECRET = "secret-merchant-key-should-never-be-exposed"


def response(data=None, status=200, json_error=None):
    result = Mock(status_code=status)
    if json_error is not None:
        result.json.side_effect = json_error
    else:
        result.json.return_value = data
    return result


class NowPaymentsClientTests(TestCase):
    @patch.object(NowPaymentsClient, "API_KEY", SECRET)
    @patch("billing.payment_gateways.nowpayment.requests.post")
    def test_pay_success_preserves_payload_and_result(self, post):
        post.return_value = response({"invoice_url": "https://nowpayments.io/payment/?iid=321", "id": 321})

        result = NowPaymentsClient.pay(10, "order", "order-1")

        self.assertEqual(result, {"status": True, "url": "https://nowpayments.io/payment/?iid=321", "payment_id": 321})
        self.assertEqual(post.call_args.kwargs["headers"]["x-api-key"], SECRET)
        self.assertEqual(post.call_args.kwargs["json"]["order_id"], "order-1")
        self.assertEqual(post.call_args.kwargs["timeout"], 10)
        self.assertFalse(post.call_args.kwargs["allow_redirects"])

    @patch("billing.payment_gateways.nowpayment.requests.post")
    def test_pay_fails_closed_without_leaking_gateway_errors(self, post):
        cases = [
            response({"message": SECRET}, status=401),
            response({"message": SECRET}),
            response({"invoice_url": "https://nowpayments.io/payment", "id": 123}, status=302),
            response(json_error=ValueError(SECRET)),
            response([]),
            requests.exceptions.Timeout(SECRET),
            requests.exceptions.ConnectionError(SECRET),
            requests.exceptions.RequestException(SECRET),
        ]
        for case in cases:
            with self.subTest(case=case):
                post.reset_mock(side_effect=True, return_value=True)
                if isinstance(case, Exception):
                    post.side_effect = case
                else:
                    post.return_value = case
                result = NowPaymentsClient.pay(10, "order", "order-1")
                self.assertEqual(result, {"status": False, "error": GATEWAY_ERROR})
                self.assertNotIn(SECRET, repr(result))

    @patch("billing.payment_gateways.nowpayment.requests.post")
    def test_pay_rejects_unsafe_urls_and_malformed_invoice(self, post):
        for url in (
            "javascript:alert(1)",
            "http://nowpayments.io/payment",
            "https://nowpayments.io.evil.example/payment",
            "https://nowpayments.io@evil.example/payment",
            "https://user@nowpayments.io/payment",
            "https://nowpayments.io:444/payment",
            "https://nowpayments.io\\evil.example/payment",
            "https://nowpayments.io/\nattack",
            {"url": "https://nowpayments.io"},
        ):
            with self.subTest(url=url):
                post.return_value = response({"invoice_url": url, "id": 123})
                self.assertFalse(NowPaymentsClient.pay(10, "order", "order-1")["status"])
        for invoice_id in (None, "", SECRET, {"credential": SECRET}):
            with self.subTest(invoice_id=invoice_id):
                post.return_value = response({"invoice_url": "https://nowpayments.io/payment", "id": invoice_id})
                result = NowPaymentsClient.pay(10, "order", "order-1")
                self.assertFalse(result["status"])
                self.assertNotIn(SECRET, repr(result))

    @patch("billing.payment_gateways.nowpayment.requests.get")
    def test_verify_requires_successful_matching_finished_payment(self, get):
        data = {"payment_id": 123, "payment_status": "finished", "order_id": "order-1"}
        get.return_value = response(data)
        self.assertEqual(NowPaymentsClient.verify("123"), {"status": True, "data": data})
        self.assertTrue(get.call_args.args[0].endswith("/payment/123"))
        self.assertEqual(get.call_args.kwargs["timeout"], 10)
        self.assertFalse(get.call_args.kwargs["allow_redirects"])

        data = {"payment_id": 123, "payment_status": "confirming"}
        get.return_value = response(data)
        self.assertEqual(NowPaymentsClient.verify(123), {"status": False, "data": data})

        for body, status in (
            ({"payment_id": 456, "payment_status": "finished"}, 200),
            ({"payment_status": "finished"}, 200),
            ({"payment_id": 123, "payment_status": "finished"}, 400),
            ({"payment_id": 123, "payment_status": "finished"}, 302),
            ({"payment_id": 123, "payment_status": SECRET}, 200),
            ({"payment_id": 123, "payment_status": ["finished"]}, 200),
            ({"message": SECRET}, 200),
            ([], 200),
        ):
            with self.subTest(body=body, status=status):
                get.return_value = response(body, status=status)
                result = NowPaymentsClient.verify(123)
                self.assertFalse(result["status"])
                self.assertNotIn(SECRET, repr(result))

    @patch("billing.payment_gateways.nowpayment.requests.get")
    def test_verify_blocks_path_injection_and_transport_failures(self, get):
        for payment_id in ("../invoice", "123?key=secret", "https://evil.example/", "", None, True, 1.5, "１２３"):
            with self.subTest(payment_id=payment_id):
                self.assertFalse(NowPaymentsClient.verify(payment_id)["status"])
                get.assert_not_called()
        for error in (requests.exceptions.Timeout(SECRET), requests.exceptions.ConnectionError(SECRET), ValueError(SECRET)):
            with self.subTest(error=error):
                get.reset_mock(side_effect=True, return_value=True)
                if isinstance(error, ValueError):
                    get.return_value = response(json_error=error)
                else:
                    get.side_effect = error
                result = NowPaymentsClient.verify(123)
                self.assertFalse(result["status"])
                self.assertNotIn(SECRET, repr(result))


class ZarinpalClientTests(TestCase):
    @patch.object(ZarinpalClient, "MERCHANT_ID", SECRET)
    @patch("billing.payment_gateways.zarinpal.requests.post")
    def test_pay_does_not_log_credentials_and_preserves_success(self, post):
        post.return_value = response({"data": {"code": 100, "authority": "A000000123"}})
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = ZarinpalClient.pay(50000, "order")
        self.assertEqual(result, {"status": True, "url": ZP_API_STARTPAY + "A000000123", "authority": "A000000123"})
        self.assertNotIn(SECRET, stdout.getvalue() + stderr.getvalue() + repr(result))
        self.assertEqual(post.call_args.kwargs["json"]["merchant_id"], SECRET)
        self.assertEqual(post.call_args.kwargs["timeout"], 10)
        self.assertFalse(post.call_args.kwargs["allow_redirects"])

    @patch("billing.payment_gateways.zarinpal.requests.post")
    def test_pay_rejects_bad_codes_authorities_and_http_failures(self, post):
        for data, status in (
            ({"data": {"code": -9, "authority": "A123"}}, 200),
            ({"data": {"code": 100, "authority": "../../evil"}}, 200),
            ({"data": {"code": 100, "authority": "A123"}}, 302),
            ({"data": {"code": 100, "authority": "A123"}}, 400),
            ({"errors": {"code": SECRET}}, 200),
            ({"data": {"code": SECRET, "authority": "A123"}}, 200),
        ):
            with self.subTest(data=data, status=status):
                post.return_value = response(data, status=status)
                result = ZarinpalClient.pay(50000, "order")
                self.assertIsNot(result["status"], True)
                self.assertNotIn(SECRET, repr(result))

    @patch("billing.payment_gateways.zarinpal.requests.post")
    def test_verify_returns_existing_result_and_fails_closed(self, post):
        post.return_value = response({"data": {"code": 100, "ref_id": 12345}})
        self.assertEqual(ZarinpalClient.verify("A123", 50000), {"status": True, "code": 100, "ref_id": 12345})
        self.assertEqual(post.call_args.kwargs["json"]["amount"], 50000)
        self.assertFalse(post.call_args.kwargs["allow_redirects"])
        for data, status in (
            ({"data": {"code": 100, "ref_id": 12345}}, 400),
            ({"data": {"code": 100, "ref_id": 12345}}, 302),
            ({"data": {"code": 100, "ref_id": SECRET}}, 200),
            ({"data": {"code": 100}}, 200),
            ({"data": {"code": SECRET}}, 200),
            ({"errors": {"code": SECRET}}, 200),
            ({"data": {"code": -51}}, 200),
        ):
            with self.subTest(data=data, status=status):
                post.return_value = response(data, status=status)
                result = ZarinpalClient.verify("A123", 50000)
                self.assertIsNot(result["status"], True)
                self.assertNotIn(SECRET, repr(result))

    @patch("billing.payment_gateways.zarinpal.requests.post")
    def test_exceptions_do_not_expose_sensitive_gateway_details(self, post):
        for method, args in ((ZarinpalClient.pay, (50000, "order")), (ZarinpalClient.verify, ("A123", 50000))):
            for error in (requests.exceptions.Timeout(SECRET), requests.exceptions.ConnectionError(SECRET), ValueError(SECRET)):
                with self.subTest(method=method.__name__, error=error):
                    post.side_effect = error
                    result = method(*args)
                    self.assertIsNone(result["status"])
                    self.assertNotIn(SECRET, repr(result))
