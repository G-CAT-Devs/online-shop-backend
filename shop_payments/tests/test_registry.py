"""The gateway registry is the only place a provider name may appear.

If these tests fail it means someone reintroduced provider-specific knowledge
into the payment state machine instead of registering a gateway.
"""

from django.test import SimpleTestCase

from shop_payments import registry
from shop_payments.models import Payment


class RegistryContentsTests(SimpleTestCase):
    def test_every_payment_provider_is_registered(self):
        # A provider in the DB choices with no registry entry would raise
        # UnknownGateway at runtime, so fail here instead.
        self.assertEqual(
            set(registry.providers()),
            set(Payment.Provider.values),
            "every Payment.Provider choice must have a GatewaySpec",
        )

    def test_each_spec_is_complete(self):
        for name, spec in registry.GATEWAYS.items():
            with self.subTest(provider=name):
                self.assertEqual(spec.name, name)
                self.assertTrue(callable(spec.config))
                self.assertTrue(callable(spec.create))
                self.assertTrue(callable(spec.describe))

    def test_only_gateways_that_settle_a_currency_declare_one(self):
        # Telegram Stars declares none on purpose: the invoice has to be created
        # by the bot, so it is never chosen automatically from an order currency.
        self.assertEqual(registry.GATEWAYS[Payment.Provider.TELEGRAM_STARS].currencies, ())
        for name, spec in registry.GATEWAYS.items():
            if name == Payment.Provider.TELEGRAM_STARS:
                continue
            with self.subTest(provider=name):
                self.assertTrue(spec.currencies, "a gateway must declare a currency")

    def test_provider_names_are_unique(self):
        names = [spec.name for spec in registry.GATEWAYS.values()]
        self.assertEqual(len(names), len(set(names)))


class CurrencyRoutingTests(SimpleTestCase):
    """Routing only returns a gateway that is actually configured."""

    ZARINPAL = {
        "SHOP_PAYMENTS_ZARINPAL_ENABLED": True,
        "SHOP_PAYMENTS_ZARINPAL_MERCHANT_ID": "7aa29d61-273f-4414-b78e-5015c2185420",
        "SHOP_PAYMENTS_ZARINPAL_CALLBACK_URL": (
            "https://merchant.testrealpay.com/api/v1/shop/payments/zarinpal/callback/"
        ),
    }
    PACKPAY = {
        "SHOP_PAYMENTS_PACKPAY_ENABLED": True,
        "SHOP_PAYMENTS_PACKPAY_CLIENT_ID": "test-client-id",
        "SHOP_PAYMENTS_PACKPAY_CLIENT_SECRET": "test-client-secret-0123456789",
        "SHOP_PAYMENTS_PACKPAY_REFRESH_TOKEN": "test-refresh-token",
        "SHOP_PAYMENTS_PACKPAY_CALLBACK_URL": (
            "https://merchant.testrealpay.com/api/v1/shop/payments/packpay/callback/"
        ),
    }
    NOWPAYMENTS = {
        "SHOP_PAYMENTS_NOWPAYMENTS_ENABLED": True,
        "SHOP_PAYMENTS_NOWPAYMENTS_API_KEY": "np_realistic_test_key_0123456789abcdef",
        "SHOP_PAYMENTS_NOWPAYMENTS_IPN_SECRET": "a-long-secure-ipn-secret-for-tests-123",
        "SHOP_PAYMENTS_NOWPAYMENTS_IPN_URL": (
            "https://merchant.testrealpay.com/api/v1/shop/payments/nowpayments/ipn/"
        ),
        "SHOP_PAYMENTS_NOWPAYMENTS_PAY_CURRENCY": "usdttrc20",
    }

    def test_irt_prefers_zarinpal_while_both_are_configured(self):
        with self.settings(**self.ZARINPAL, **self.PACKPAY):
            self.assertEqual(
                registry.provider_for_currency("IRT"), Payment.Provider.ZARINPAL
            )

    def test_irt_falls_back_to_packpay_when_zarinpal_is_disabled(self):
        with self.settings(
            SHOP_PAYMENTS_ZARINPAL_ENABLED=False,
            **self.PACKPAY,
        ):
            self.assertEqual(registry.provider_for_currency("IRT"), Payment.Provider.PACKPAY)

    def test_usd_routes_to_nowpayments(self):
        with self.settings(**self.NOWPAYMENTS):
            self.assertEqual(
                registry.provider_for_currency("USD"), Payment.Provider.NOWPAYMENTS
            )

    def test_a_supported_but_unconfigured_currency_is_not_configured(self):
        with self.settings(SHOP_PAYMENTS_ZARINPAL_ENABLED=False,
                           SHOP_PAYMENTS_PACKPAY_ENABLED=False,
                           SHOP_PAYMENTS_NOWPAYMENTS_ENABLED=False):
            for currency in ("IRT", "USD"):
                with self.subTest(currency=currency):
                    # A gateway exists for it, so this is "not configured" (503),
                    # not "unsupported" (404/409).
                    with self.assertRaises(registry.NoGatewayConfigured):
                        registry.provider_for_currency(currency)

    def test_unsupported_currency_is_an_error(self):
        # Cross-currency charging belongs to the quote layer; routing must never
        # silently pick a gateway that cannot settle the order.
        for currency in ("EUR", "", None):
            with self.subTest(currency=currency):
                with self.assertRaises(registry.UnknownGateway):
                    registry.provider_for_currency(currency)


class LookupTests(SimpleTestCase):
    def test_unknown_provider_raises(self):
        with self.assertRaises(registry.UnknownGateway):
            registry.get("not-a-gateway")

    def test_lookup_returns_the_same_spec(self):
        for name in registry.providers():
            with self.subTest(provider=name):
                self.assertIs(registry.get(name), registry.GATEWAYS[name])
