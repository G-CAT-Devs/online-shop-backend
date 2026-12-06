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
                self.assertTrue(spec.currencies, "a gateway must declare a currency")
                self.assertTrue(callable(spec.config))
                self.assertTrue(callable(spec.create))
                self.assertTrue(callable(spec.describe))

    def test_provider_names_are_unique(self):
        names = [spec.name for spec in registry.GATEWAYS.values()]
        self.assertEqual(len(names), len(set(names)))


class CurrencyRoutingTests(SimpleTestCase):
    def test_irt_routes_to_zarinpal(self):
        self.assertEqual(
            registry.provider_for_currency("IRT"), Payment.Provider.ZARINPAL
        )

    def test_usd_routes_to_nowpayments(self):
        self.assertEqual(
            registry.provider_for_currency("USD"), Payment.Provider.NOWPAYMENTS
        )

    def test_unsupported_currency_is_an_error_not_a_guess(self):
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
