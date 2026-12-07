"""Automatic delivery, tested against the documented supplier contracts.

No network: every supplier call is mocked. These tests exist because the code
spends real money, so each guard gets a test rather than a comment.
"""

from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from shop.models import Category, Order, OrderItem, Product
from shop_suppliers import auto_delivery
from shop_suppliers.models import EncryptedDelivery, Fulfillment, SupplierProduct


class DeliveryHarness(TestCase):
    def setUp(self):
        from cryptography.fernet import Fernet
        from django.conf import settings

        settings.SHOP_SUPPLIERS_FERNET_KEY = Fernet.generate_key().decode()
        settings.SHOP_SUPPLIERS_AKUNDING_API_KEY = "ak_test_key_0123456789abcdef"
        settings.SHOP_SUPPLIERS_AIX_API_KEY = "aix_live_test_0123456789abcdef"

        user = get_user_model().objects.create_user(username="buyer")
        category = Category.objects.create(name="Cat", slug="cat")
        product = Product.objects.create(
            category=category, name="Apple Music 5 Months", slug="apple-music",
            kind=Product.Kind.SUBSCRIPTION, price=Decimal("0.38"),
            currency="USD", provider="akunding", external_sku="103",
        )
        self.order = Order.objects.create(
            user=user, total_amount=Decimal("0.38"), currency="USD", status="paid"
        )
        self.item = OrderItem.objects.create(
            order=self.order, product=product, product_name="Apple Music 5 Months",
            quantity=1, unit_price=Decimal("0.38"), total_price=Decimal("0.38"),
            provider="akunding", external_sku="103",
        )
        SupplierProduct.objects.create(
            provider="akunding", external_sku="103", name="Apple Music 5 Months",
            supplier_price=Decimal("0.30000000"), supplier_stock=191,
            available=True, last_seen_sync=__import__("uuid").uuid4(),
        )

    def fixture(self, *responses):
        """Patch _request with a queue of (status, body) results."""
        return patch.object(auto_delivery, "_request", side_effect=list(responses))

    def balance(self, value="5.00"):
        return (200, {"balance": float(value)})


class AkundingTests(DeliveryHarness):
    def test_a_delivered_order_stores_the_codes(self):
        with self.fixture(
            self.balance(),
            (200, {"id": 2, "status": "delivered", "items": ["CODE-1"], "charged": 0.3}),
        ):
            summary = auto_delivery.deliver_paid_order(self.order)

        self.assertEqual(summary["delivered"], 1)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "fulfilled")
        self.assertEqual(EncryptedDelivery.objects.count(), 1)
        row = EncryptedDelivery.objects.get()
        self.assertNotIn(b"CODE-1", bytes(row.ciphertext))

    def test_the_idempotency_key_is_sent_and_stable(self):
        calls = []

        def fake(provider, method, url, body=None, headers=None):
            calls.append((provider, method, url, body, headers))
            if "me" in url:
                return self.balance()
            return (200, {"id": 2, "status": "delivered", "items": ["C"], "charged": 0.3})

        with patch.object(auto_delivery, "_request", side_effect=fake):
            auto_delivery.deliver_paid_order(self.order)

        purchase = [c for c in calls if c[1] == "POST"][0]
        fulfillment = Fulfillment.objects.get()
        self.assertEqual(purchase[4]["X-Idempotency-Key"], str(fulfillment.request_id))

    def test_insufficient_balance_does_not_buy_and_alerts(self):
        with patch.object(auto_delivery, "alert") as alert, self.fixture(self.balance("0.10")):
            summary = auto_delivery.deliver_paid_order(self.order)
        self.assertEqual(summary["refused"], 1)
        alert.assert_called_once()
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "paid")  # never silently fulfilled

    def test_a_timeout_is_reviewed_and_never_retried(self):
        with patch.object(auto_delivery, "alert") as alert, self.fixture(
            self.balance(), auto_delivery.PurchaseUncertain("timeout")
        ):
            summary = auto_delivery.deliver_paid_order(self.order)
        self.assertEqual(summary["uncertain"], 1)
        alert.assert_called_once()
        self.assertEqual(Fulfillment.objects.get().status, "review")
        self.assertEqual(EncryptedDelivery.objects.count(), 0)

    def test_paid_with_empty_items_polls_then_delivers(self):
        with patch("time.sleep"), self.fixture(
            self.balance(),
            (200, {"id": 7, "status": "paid", "items": []}),
            (200, {"id": 7, "status": "delivered", "items": ["LATE-CODE"]}),
        ):
            summary = auto_delivery.deliver_paid_order(self.order)
        self.assertEqual(summary["delivered"], 1)

    def test_an_already_delivered_item_is_not_bought_again(self):
        auto_delivery._store(self._fulfilment(), ["EXISTING"])
        with self.fixture(self.balance()):
            summary = auto_delivery.deliver_paid_order(self.order)
        self.assertEqual(summary["delivered"], 0)

    def _fulfilment(self):
        fulfilment, _ = Fulfillment.objects.get_or_create(order_item=self.item)
        return fulfilment


class AixTests(DeliveryHarness):
    def setUp(self):
        super().setUp()
        self.item.provider = "aix"
        self.item.external_sku = "gemini_full_cdk_3m"
        self.item.save(update_fields=["provider", "external_sku"])
        SupplierProduct.objects.create(
            provider="aix", external_sku="gemini_full_cdk_3m", name="Gemini",
            supplier_price=Decimal("2.00"), supplier_stock=22, available=True,
            last_seen_sync=__import__("uuid").uuid4(),
        )

    def test_max_total_is_ours_and_above_the_snapshot(self):
        bodies = []

        def fake(provider, method, url, body=None, headers=None):
            if method == "GET":
                return self.balance()
            bodies.append(body)
            return (201, {"id": 9, "status": "delivered", "items": ["AIX-CODE"]})

        with patch.object(auto_delivery, "_request", side_effect=fake):
            summary = auto_delivery.deliver_paid_order(self.order)

        self.assertEqual(summary["delivered"], 1)
        self.assertEqual(bodies[0]["request_id"], str(Fulfillment.objects.get().request_id))
        self.assertGreaterEqual(float(bodies[0]["max_total"]), 2.0)
        self.assertLess(float(bodies[0]["max_total"]), 3.0)

    def test_price_changed_charges_nothing(self):
        with patch.object(auto_delivery, "alert") as alert, self.fixture(
            self.balance(),
            (409, {"error": {"code": "PRICE_CHANGED"}}),
        ):
            summary = auto_delivery.deliver_paid_order(self.order)
        self.assertEqual(summary["refused"], 1)
        alert.assert_called_once()
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "paid")

    def test_a_timeout_recovers_by_request_id_instead_of_rebuying(self):
        seen = []

        def fake(provider, method, url, body=None, headers=None):
            seen.append((method, url))
            if method == "GET" and "/balance" in url:
                return self.balance()
            if method == "POST":
                raise auto_delivery.PurchaseUncertain("timeout")
            return (200, {"id": 9, "status": "delivered", "items": ["RECOVERED"]})

        with patch.object(auto_delivery, "_request", side_effect=fake):
            summary = auto_delivery.deliver_paid_order(self.order)

        self.assertEqual(summary["delivered"], 1)
        posts = [s for s in seen if s[0] == "POST"]
        self.assertEqual(len(posts), 1, "a timeout must never trigger a second purchase")
        self.assertTrue(any("request_id=" in url for _m, url in seen))

