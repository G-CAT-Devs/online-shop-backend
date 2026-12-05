"""All HTTP is mocked; no supplier credentials or traffic are needed."""

import copy
import json
import ssl
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from email.utils import format_datetime
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings
from django.views.debug import ExceptionReporter

from shop_suppliers.clients import (
    AixClient,
    AkundingClient,
    SupplierClientError,
    SupplierConfigurationError,
    SupplierRateLimitError,
    SupplierResponseError,
    SupplierTransportError,
    _decode_json,
)


def _json(value):
    return json.dumps(value, separators=(",", ":")).encode("utf-8")


def _aix_product(**overrides):
    return {
        "id": "opaque-1",
        "name": "Account",
        "price": "8.00",
        "currency": "USDT",
        "stock": 24,
        "api_order_enabled": True,
        "delivery": "instant",
        **overrides,
    }


def _akunding_product(**overrides):
    return {
        "id": 1,
        "name": "Account",
        "your_price": 2.0,
        "stock": 20,
        "available": True,
        **overrides,
    }


class FakeResponse:
    def __init__(self, status=200, body=b"{}", headers=None, failure=None):
        self.status = status
        self.body = body
        self.headers = headers or {}
        self.failure = failure
        self.closed = False
        self.released = False
        self.read_count = 0

    def read(self, amount, decode_content=None):
        self.read_count += 1
        if self.failure:
            raise self.failure
        assert decode_content is False
        chunk, self.body = self.body[:amount], self.body[amount:]
        return chunk

    def close(self):
        self.closed = True

    def release_conn(self):
        self.released = True


class SupplierClientTests(SimpleTestCase):
    def setUp(self):
        super().setUp()
        self.aix_token = uuid.uuid4().hex
        self.akunding_token = uuid.uuid4().hex
        self.options = override_settings(
            SHOP_SUPPLIERS_AIX_API_KEY=self.aix_token,
            SHOP_SUPPLIERS_AKUNDING_API_KEY=self.akunding_token,
        )
        self.options.enable()
        self.addCleanup(self.options.disable)
        self.pool_patch = patch("shop_suppliers.clients.urllib3.PoolManager")
        self.pool_class = self.pool_patch.start()
        self.addCleanup(self.pool_patch.stop)
        self.pool = self.pool_class.return_value
        self.sleep_patch = patch("shop_suppliers.clients.time.sleep")
        self.sleep = self.sleep_patch.start()
        self.addCleanup(self.sleep_patch.stop)

    def response(self, body, status=200, headers=None):
        response = FakeResponse(status=status, body=body, headers=headers)
        self.pool.request.return_value = response
        return response

    def test_fixed_get_urls_headers_and_transport_security(self):
        cases = (
            (
                AixClient,
                "list_products",
                "https://api.aixstorex.com/api/products",
                _json({"ok": True, "products": [_aix_product()]}),
                self.aix_token,
            ),
            (
                AixClient,
                "get_balance",
                "https://api.aixstorex.com/api/balance",
                _json({"ok": True, "balance": "25.40", "currency": "USDT"}),
                self.aix_token,
            ),
            (
                AkundingClient,
                "list_products",
                "https://akunding.shop/api/v1/products?include_out_of_stock=true",
                _json([_akunding_product()]),
                self.akunding_token,
            ),
            (
                AkundingClient,
                "get_balance",
                "https://akunding.shop/api/v1/me",
                _json({"balance": 100.0}),
                self.akunding_token,
            ),
        )
        for client_class, method, url, body, token in cases:
            with self.subTest(client=client_class.__name__, method=method):
                self.pool_class.reset_mock()
                self.pool.reset_mock()
                response = self.response(body)
                with patch.dict(
                    "os.environ",
                    {"HTTPS_PROXY": "http://proxy.invalid:8080"},
                ):
                    client = client_class()
                    getattr(client, method)()
                kwargs = self.pool_class.call_args.kwargs
                self.assertEqual(kwargs["ssl_context"].verify_mode, ssl.CERT_REQUIRED)
                self.assertTrue(kwargs["ssl_context"].check_hostname)
                self.assertIs(kwargs["retries"], False)
                self.assertNotIn("proxy_url", kwargs)
                args, options = self.pool.request.call_args
                self.assertEqual(args, ("GET", url))
                self.assertNotIn(token, url)
                self.assertEqual(options["headers"]["Authorization"], f"Bearer {token}")
                self.assertEqual(options["headers"]["Accept-Encoding"], "identity")
                self.assertIs(options["redirect"], False)
                self.assertIs(options["retries"], False)
                self.assertIs(options["preload_content"], False)
                self.assertIs(options["decode_content"], False)
                self.assertEqual(options["timeout"].connect_timeout, 3.0)
                self.assertEqual(options["timeout"].read_timeout, 8.0)
                self.assertNotIn("body", options)
                self.assertNotIn("fields", options)
                self.assertTrue(response.closed)
                self.assertTrue(response.released)

    def test_only_read_only_operations_are_public(self):
        for cls in (AixClient, AkundingClient):
            client = cls()
            self.assertEqual(
                {name for name in dir(client) if not name.startswith("_")},
                {"list_products", "get_balance"},
            )
            with self.assertRaises(SupplierClientError):
                client._get("https://unrelated.invalid/")
            self.pool.request.assert_not_called()

    def test_normalization_and_disabled_products(self):
        self.response(
            _json(
                {
                    "ok": True,
                    "products": [
                        _aix_product(),
                        _aix_product(id="off", api_order_enabled=False),
                        _aix_product(id="manual", delivery="manual"),
                        _aix_product(id="empty", stock=0),
                    ],
                }
            )
        )
        products = AixClient().list_products()
        self.assertEqual(
            products[0],
            {
                "external_sku": "opaque-1",
                "name": "Account",
                "description": "",
                "supplier_price": Decimal("8.00"),
                "currency": "USDT",
                "supplier_stock": 24,
                "available": True,
            },
        )
        self.assertEqual([p["available"] for p in products], [True, False, False, False])
        self.response(
            b'[{"id":1,"name":"A","your_price":1.23456789,"stock":20,"available":true},'
            b'{"id":2,"name":"B","your_price":"3.40","stock":0,"available":true},'
            b'{"id":3,"name":"C","your_price":2,"stock":2,"available":false}]'
        )
        products = AkundingClient().list_products()
        self.assertEqual(products[0]["external_sku"], "1")
        self.assertEqual(products[0]["supplier_price"], Decimal("1.23456789"))
        self.assertEqual([p["available"] for p in products], [True, False, False])

    def test_product_descriptions_are_preserved_and_bounded(self):
        self.response(
            _json(
                {
                    "ok": True,
                    "products": [
                        _aix_product(description="One month plan\nSupports 1 device"),
                        _aix_product(id="no-desc", description=None),
                    ],
                }
            )
        )
        products = AixClient().list_products()
        self.assertEqual(products[0]["description"], "One month plan\nSupports 1 device")
        self.assertEqual(products[1]["description"], "")

        # Akunding separates description and features; both are kept.
        self.response(
            _json(
                [
                    _akunding_product(description="Instant code", features="Works worldwide"),
                    _akunding_product(id=2, description="", features=""),
                ]
            )
        )
        products = AkundingClient().list_products()
        self.assertEqual(products[0]["description"], "Instant code\n\nWorks worldwide")
        self.assertEqual(products[1]["description"], "")

        # Oversized or binary descriptions reject the whole catalog.
        for client_class, body in (
            (
                AixClient,
                _json({"ok": True, "products": [_aix_product(description="x" * 10_001)]}),
            ),
            (
                AkundingClient,
                _json([_akunding_product(description="bad\x00text")]),
            ),
        ):
            with self.subTest(client=client_class.__name__):
                self.response(body)
                with self.assertRaises(SupplierResponseError):
                    client_class().list_products()

    def test_balances_are_decimal_usdt_and_do_not_assume_foreign_currency(self):
        self.response(b'{"ok":true,"balance":"25.40","currency":"USDT"}')
        self.assertEqual(AixClient().get_balance(), {"amount": Decimal("25.40"), "currency": "USDT"})
        self.response(b'{"balance":100.00000001}')
        self.assertEqual(
            AkundingClient().get_balance(), {"amount": Decimal("100.00000001"), "currency": "USDT"}
        )
        for cls, body in (
            (AixClient, b'{"ok":true,"balance":1,"currency":"USD"}'),
            (AkundingClient, b'{"balance":1,"currency":"USD"}'),
        ):
            with self.subTest(client=cls.__name__):
                self.response(body)
                with self.assertRaises(SupplierResponseError):
                    cls().get_balance()

    def test_invalid_or_overflowing_products_fail_the_whole_catalog(self):
        cases = (
            {"id": ""},
            {"id": "x" * 256},
            {"id": True},
            {"id": 1},
            {"id": "\ud800"},
            {"name": "x" * 256},
            {"name": "\udfff"},
            {"name": " "},
            {"name": "Bad\nname"},
            {"price": "-1"},
            {"price": "NaN"},
            {"price": "Infinity"},
            {"price": "1000000000000"},
            {"price": "0.000000001"},
            {"price": True},
            {"stock": True},
            {"stock": -1},
            {"stock": 2_147_483_648},
            {"stock": 1.5},
            {"currency": "USD"},
            {"api_order_enabled": "true"},
            {"delivery": None},
            {"delivery": "\ud800"},
        )
        for mutation in cases:
            with self.subTest(mutation=mutation):
                bad = _aix_product(**mutation)
                self.response(_json({"ok": True, "products": [_aix_product(), bad]}))
                with self.assertRaises(SupplierResponseError):
                    AixClient().list_products()
        for mutation in (
            {"id": "1"},
            {"id": 0},
            {"id": -1},
            {"id": True},
            {"your_price": "0.000000001"},
            {"your_price": "1e9999"},
            {"available": 1},
            {"stock": False},
            {"currency": "IRR"},
        ):
            with self.subTest(akunding=mutation):
                self.response(_json([_akunding_product(**mutation)]))
                with self.assertRaises(SupplierResponseError):
                    AkundingClient().list_products()

    def test_malformed_json_envelopes_duplicate_keys_and_ids(self):
        invalid = (
            b"not json",
            b"\xff",
            b'{"ok":true,"products":NaN}',
            b'{"ok":true,"products":1e99999999999999999999999999999999}',
            b'{"ok":true,"ok":true,"products":[]}',
            b'{"ok":false,"products":[]}',
            b'{"ok":true,"products":{}}',
            b'[]',
            _json({"ok": True, "products": [_aix_product(), copy.deepcopy(_aix_product())]}),
        )
        for body in invalid:
            with self.subTest(body=body):
                self.response(body)
                with self.assertRaises(SupplierResponseError):
                    AixClient().list_products()
        self.response(_json([_akunding_product(id=1), _akunding_product(id=1)]))
        with self.assertRaises(SupplierResponseError):
            AkundingClient().list_products()

    def test_response_limit_and_unsupported_compression(self):
        response = self.response(b"x" * (5 * 1024 * 1024 + 1))
        with self.assertRaises(SupplierResponseError):
            AixClient().list_products()
        self.assertTrue(response.closed)
        self.assertTrue(response.released)
        compressed = self.response(b"sensitive", headers={"Content-Encoding": "gzip"})
        with self.assertRaises(SupplierResponseError):
            AixClient().list_products()
        self.assertEqual(compressed.read_count, 0)

    def test_redirects_and_nonretryable_status_rejected_without_reading_body(self):
        for status in (301, 302, 307, 308, 400, 401, 403, 404):
            with self.subTest(status=status):
                self.pool.reset_mock()
                response = self.response(
                    b"sensitive response",
                    status=status,
                    headers={"Location": "https://unrelated.invalid/"},
                )
                with self.assertRaises(SupplierResponseError):
                    AixClient().list_products()
                self.assertEqual(self.pool.request.call_count, 1)
                self.assertEqual(response.read_count, 0)
                self.assertTrue(response.closed)

    def test_retry_after_seconds_and_http_date_never_retry_early(self):
        rate = FakeResponse(429, headers={"Retry-After": "3"})
        ok = FakeResponse(body=b'{"ok":true,"products":[]}')
        self.pool.request.side_effect = [rate, ok]
        self.assertEqual(AixClient().list_products(), [])
        self.sleep.assert_called_once_with(3)
        self.assertEqual(self.pool.request.call_count, 2)
        self.assertEqual(rate.read_count, 0)
        self.assertTrue(rate.closed)
        self.sleep.reset_mock()
        self.pool.reset_mock(side_effect=True)
        now = datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone.utc)
        future = now + timedelta(seconds=4)
        self.pool.request.side_effect = [
            FakeResponse(429, headers={"Retry-After": format_datetime(future, usegmt=True)}),
            FakeResponse(body=b'{"ok":true,"products":[]}'),
        ]
        with patch("shop_suppliers.clients.datetime") as clock:
            clock.now.return_value = now
            self.assertEqual(AixClient().list_products(), [])
        self.sleep.assert_called_once_with(4.0)

    def test_rate_limit_with_unusable_or_long_delay_does_not_retry(self):
        for header in (None, "garbage", "6", "-1", "9" * 100):
            with self.subTest(header=header):
                self.pool.reset_mock(side_effect=True)
                self.sleep.reset_mock()
                self.response(b"private", status=429, headers={"Retry-After": header})
                with self.assertRaises(SupplierRateLimitError):
                    AkundingClient().get_balance()
                self.assertEqual(self.pool.request.call_count, 1)
                self.sleep.assert_not_called()

    def test_rate_and_transient_retries_are_bounded(self):
        self.pool.request.side_effect = lambda *a, **k: FakeResponse(
            429, headers={"Retry-After": "0"}
        )
        with self.assertRaises(SupplierRateLimitError):
            AixClient().list_products()
        self.assertEqual(self.pool.request.call_count, 3)
        self.assertEqual(self.sleep.call_count, 2)
        self.pool.reset_mock(side_effect=True)
        self.sleep.reset_mock()
        self.pool.request.side_effect = [
            FakeResponse(503),
            FakeResponse(502),
            FakeResponse(body=b'{"balance":1}'),
        ]
        self.assertEqual(AkundingClient().get_balance()["amount"], Decimal("1"))
        self.assertEqual(self.pool.request.call_count, 3)
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [0.25, 0.5])
        for call in self.pool.request.call_args_list:
            self.assertEqual(call.args[0], "GET")
            self.assertIs(call.kwargs["retries"], False)

    def test_503_retry_after_is_honored_or_rejected(self):
        self.pool.request.side_effect = [
            FakeResponse(503, headers={"Retry-After": "3"}),
            FakeResponse(body=b'{"balance":1}'),
        ]
        self.assertEqual(AkundingClient().get_balance()["amount"], Decimal("1"))
        self.sleep.assert_called_once_with(3)
        self.assertEqual(self.pool.request.call_count, 2)
        for header in ("invalid", "6"):
            with self.subTest(header=header):
                self.pool.reset_mock(side_effect=True)
                self.sleep.reset_mock()
                self.response(b"private", status=503, headers={"Retry-After": header})
                with self.assertRaises(SupplierTransportError):
                    AkundingClient().get_balance()
                self.assertEqual(self.pool.request.call_count, 1)
                self.sleep.assert_not_called()

    def test_sanitized_errors_do_not_chain_expose_credentials_or_provider_body(self):
        sensitive = uuid.uuid4().hex
        self.pool.request.side_effect = RuntimeError(f"{self.aix_token} {sensitive}")
        with self.assertRaises(SupplierTransportError) as caught:
            AixClient().list_products()
        self.assertNotIn(self.aix_token, str(caught.exception))
        self.assertNotIn(sensitive, str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)
        self.assertIsNone(caught.exception.__context__)
        self.pool.reset_mock(side_effect=True)
        self.response(sensitive.encode())
        with self.assertRaises(SupplierResponseError) as caught:
            AixClient().list_products()
        self.assertNotIn(sensitive, str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)
        self.assertIsNone(caught.exception.__context__)
        self.pool.reset_mock(side_effect=True)
        self.pool.request.return_value = FakeResponse(failure=RuntimeError(sensitive))
        with self.assertRaises(SupplierTransportError) as caught:
            AixClient().list_products()
        self.assertNotIn(sensitive, str(caught.exception))
        self.assertIsNone(caught.exception.__context__)

    @override_settings(DEBUG=False)
    def test_django_exception_reports_hide_client_secrets_and_payloads(self):
        sensitive_body = uuid.uuid4().hex
        body = _json({"ok": True, "products": [_aix_product(name=sensitive_body, stock=True)]})
        self.response(body)
        client = AixClient()

        def render_report(call):
            try:
                call()
            except SupplierClientError as exc:
                return ExceptionReporter(None, type(exc), exc, exc.__traceback__).get_traceback_html()
            self.fail("Expected a sanitized supplier exception")

        # Sensitive data is passed into suppliers only; keep it out of this
        # outer test frame's locals when generating the production report.
        html = render_report(client.list_products)
        self.assertNotIn(sensitive_body, html)
        self.assertNotIn(self.aix_token, html)
        self.response(b"private invalid json " + sensitive_body.encode())
        html = render_report(client.list_products)
        self.assertNotIn(sensitive_body, html)
        self.assertNotIn(self.aix_token, html)
        self.response(
            _json({"ok": True, "products": [_aix_product(name=sensitive_body + "\ud800")]})
        )
        html = render_report(client.list_products)
        self.assertNotIn(sensitive_body, html)
        self.assertNotIn(self.aix_token, html)
        self.pool.reset_mock(side_effect=True)
        self.pool.request.side_effect = RuntimeError(sensitive_body + self.aix_token)
        html = render_report(client.list_products)
        self.assertNotIn(sensitive_body, html)
        self.assertNotIn(self.aix_token, html)
        try:
            _decode_json(sensitive_body.encode())
        except SupplierResponseError as exc:
            # Exclude this test's own caller frame, which intentionally holds
            # the fixture body; the client cannot redact a caller's variables.
            html = ExceptionReporter(
                None, type(exc), exc, exc.__traceback__.tb_next
            ).get_traceback_html()
        else:
            self.fail("Expected a sanitized supplier exception")
        self.assertNotIn(sensitive_body, html)

    def test_missing_or_invalid_key_does_not_make_a_request(self):
        for value in (None, "", "bad\nheader"):
            with self.subTest(value=value):
                with override_settings(SHOP_SUPPLIERS_AIX_API_KEY=value):
                    with self.assertRaises(SupplierConfigurationError):
                        AixClient()
                self.pool.request.assert_not_called()
