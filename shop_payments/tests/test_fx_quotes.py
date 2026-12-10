"""Equivalent pricing: one value, several currencies, one frozen rate."""

from decimal import Decimal
from unittest.mock import patch

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from shop_payments import fx, quotes


class FxParsingTests(SimpleTestCase):
    def test_tgju_rials_become_toman(self):
        payload = {"current": {"price_dollar_rl": {"p": "2,933,800"}}}
        with patch("shop_payments.fx.requests.get") as get:
            get.return_value.status_code = 200
            get.return_value.json.return_value = payload
            self.assertEqual(fx.fetch_usd_irt_toman(), Decimal("293380"))

    def test_unreadable_amount_is_refused(self):
        for raw in ("", "abc", None, True, "0"):
            payload = {"current": {"price_dollar_rl": {"p": raw}}}
            with self.subTest(raw=raw):
                with patch("shop_payments.fx.requests.get") as get:
                    get.return_value.status_code = 200
                    get.return_value.json.return_value = payload
                    with self.assertRaises(fx.RateUnavailable):
                        fx.fetch_usd_irt_toman()

    def test_implausible_rate_is_refused(self):
        # 3 rial = 0.3 toman: a broken feed, not a market move.
        payload = {"current": {"price_dollar_rl": {"p": "3"}}}
        with patch("shop_payments.fx.requests.get") as get:
            get.return_value.status_code = 200
            get.return_value.json.return_value = payload
            with self.assertRaises(fx.RateUnavailable):
                fx.fetch_usd_irt_toman()

    def test_http_error_is_unavailable(self):
        with patch("shop_payments.fx.requests.get") as get:
            get.return_value.status_code = 503
            with self.assertRaises(fx.RateUnavailable):
                fx.fetch_usd_irt_toman()


class FxResolutionTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    @override_settings(SHOP_FX_USD_IRT_TOMAN="")
    def test_explicit_setting_wins_over_the_feed(self):
        with override_settings(SHOP_FX_USD_IRT_TOMAN="310000"):
            with patch("shop_payments.fx.fetch_usd_irt_toman") as fetch:
                self.assertEqual(fx.usd_irt_toman(), Decimal("310000"))
                fetch.assert_not_called()

    @override_settings(SHOP_FX_USD_IRT_TOMAN="")
    def test_last_known_rate_survives_a_feed_outage(self):
        with patch("shop_payments.fx.requests.get") as get:
            get.return_value.status_code = 200
            get.return_value.json.return_value = {
                "current": {"price_dollar_rl": {"p": "2,933,800"}}
            }
            self.assertEqual(fx.usd_irt_toman(), Decimal("293380"))

        cache.delete(fx.CACHE_KEY)  # expire the fresh copy, keep the last-known one
        with patch("shop_payments.fx.requests.get") as get:
            get.side_effect = __import__("requests").RequestException("down")
            self.assertEqual(fx.usd_irt_toman(), Decimal("293380"))


class QuoteTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    @override_settings(SHOP_FX_USD_IRT_TOMAN="300000", SHOP_FX_USD_IRT_MARGIN_PERCENT="0")
    def test_usd_order_paid_in_toman(self):
        q = quotes.quote_for_method("packpay", Decimal("10.00"), "USD")
        self.assertEqual(q.charge_currency, "IRT")
        self.assertEqual(q.charge_amount, Decimal("3000000"))

    @override_settings(SHOP_FX_USD_IRT_TOMAN="300000", SHOP_FX_USD_IRT_MARGIN_PERCENT="10")
    def test_margin_is_applied(self):
        q = quotes.quote_for_method("packpay", Decimal("10.00"), "USD")
        self.assertEqual(q.charge_amount, Decimal("3300000"))

    @override_settings(SHOP_FX_USD_IRT_TOMAN="", SHOP_FX_STARS_PER_USD="80")
    def test_usd_order_paid_in_stars_rounds_up(self):
        with patch("shop_payments.fx.usd_irt_toman", return_value=Decimal("300000")):
            q = quotes.quote_for_method("telegram_stars", Decimal("12.50"), "USD")
        self.assertEqual(q.charge_currency, "XTR")
        self.assertEqual(q.charge_amount, Decimal("1000"))  # 12.5 * 80

    @override_settings(SHOP_FX_STARS_PER_USD="80")
    def test_irt_order_paid_in_stars_goes_through_the_dollar(self):
        with patch("shop_payments.fx.usd_irt_toman", return_value=Decimal("300000")):
            # 3 000 000 toman / 300 000 = 10 USD -> 800 stars
            q = quotes.quote_for_method("telegram_stars", Decimal("3000000"), "IRT")
        self.assertEqual(q.charge_amount, Decimal("800"))

    @override_settings(SHOP_FX_STARS_PER_USD="80", SHOP_FX_STARS_MAX_PER_INVOICE=100)
    def test_too_many_stars_for_one_invoice_is_refused(self):
        with self.assertRaises(quotes.QuoteUnavailable):
            quotes.quote_for_method("telegram_stars", Decimal("100"), "USD")

    def test_usd_order_paid_in_usd_is_identity(self):
        q = quotes.quote_for_method("nowpayments", Decimal("56.25"), "USD")
        self.assertEqual(q.charge_currency, "USD")
        self.assertEqual(q.charge_amount, Decimal("56.25"))

    def test_unknown_method_and_currency_raise(self):
        with self.assertRaises(quotes.QuoteUnavailable):
            quotes.quote_for_method("bitcoin-lightning", Decimal("1"), "USD")
        with self.assertRaises(quotes.QuoteUnavailable):
            quotes.quote_for_method("packpay", Decimal("1"), "EUR")

    def test_non_positive_total_raises(self):
        for total in (Decimal("0"), Decimal("-5"), "abc"):
            with self.subTest(total=total):
                with self.assertRaises(quotes.QuoteUnavailable):
                    quotes.quote_for_method("packpay", total, "USD")


class ExpiryTests(SimpleTestCase):
    def test_missing_or_bad_timestamp_is_expired(self):
        for raw in (None, "", "not-a-date"):
            with self.subTest(raw=raw):
                self.assertTrue(quotes.is_expired(raw))

    def test_future_and_past(self):
        from datetime import timedelta

        from django.utils import timezone

        self.assertFalse(quotes.is_expired(timezone.now() + timedelta(minutes=5)))
        self.assertTrue(quotes.is_expired(timezone.now() - timedelta(minutes=5)))
