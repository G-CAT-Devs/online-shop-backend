"""Manual delivery: staff attach the code, only the buyer can read it.

The guard that matters is the payment ledger: an order whose status says "paid"
but which has no settled payment row must still refuse.
"""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from shop.models import Order, OrderItem
from shop_payments.models import Payment
from shop_suppliers import delivery
from shop_suppliers.models import EncryptedDelivery, Fulfillment

KEY = "test-fernet-key-should-be-overridden"


def _fernet(settings):
    from cryptography.fernet import Fernet

    settings.SHOP_SUPPLIERS_FERNET_KEY = Fernet.generate_key().decode()


class DeliveryTestCase(TestCase):
    def setUp(self):
        from django.conf import settings

        _fernet(settings)
        user_model = get_user_model()
        self.user = user_model.objects.create_user(username="buyer")
        self.other = user_model.objects.create_user(username="stranger")
        self.order = Order.objects.create(
            user=self.user, total_amount=Decimal("10.00"), currency="USD", status="paid"
        )
        self.item = OrderItem.objects.create(
            order=self.order,
            product=self._product(),
            product_name="Gemini Pro",
            quantity=1,
            unit_price=Decimal("10.00"),
            total_price=Decimal("10.00"),
            provider="akunding",
            external_sku="106",
        )
        Payment.objects.create(
            order=self.order,
            provider=Payment.Provider.NOWPAYMENTS,
            status=Payment.Status.PAID,
            amount=Decimal("10.00"),
            currency="USD",
        )

    def _product(self):
        from shop.models import Category, Product

        category = Category.objects.create(name="Cat", slug="cat")
        return Product.objects.create(
            category=category,
            name="Gemini Pro",
            slug="gemini-pro",
            kind=Product.Kind.SUBSCRIPTION,
            price=Decimal("10.00"),
            currency="USD",
        )

    def client_for(self, user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    def read(self, user=None):
        return self.client_for(user or self.user).get(f"/api/v1/shop/suppliers/items/{self.item.pk}/delivery/")


class RecordDeliveryTests(DeliveryTestCase):
    def test_a_paid_item_can_be_delivered(self):
        fulfillment = delivery.record_delivery(self.item, ["CODE-1"])
        self.assertEqual(fulfillment.status, Fulfillment.Status.DELIVERED)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "fulfilled")

    def test_the_code_is_never_stored_in_plaintext(self):
        delivery.record_delivery(self.item, ["SUPER-SECRET-CODE"])
        row = EncryptedDelivery.objects.get()
        self.assertNotIn(b"SUPER-SECRET-CODE", bytes(row.ciphertext))

    def test_an_unpaid_order_is_refused(self):
        self.order.status = "payment_pending"
        self.order.save(update_fields=["status"])
        with self.assertRaises(delivery.NotPaid):
            delivery.record_delivery(self.item, ["CODE"])

    def test_a_paid_status_without_a_settled_payment_is_refused(self):
        # The status flag alone is not proof: the ledger row is removed.
        Payment.objects.all().delete()
        self.order.status = "paid"
        self.order.save(update_fields=["status"])
        with self.assertRaises(delivery.NotPaid):
            delivery.record_delivery(self.item, ["CODE"])

    def test_recording_twice_replaces_instead_of_duplicating(self):
        delivery.record_delivery(self.item, ["FIRST"])
        delivery.record_delivery(self.item, ["SECOND"])
        self.assertEqual(Fulfillment.objects.count(), 1)
        self.assertEqual(EncryptedDelivery.objects.count(), 1)
        self.assertEqual(delivery.read_delivery(self.item.pk, self.user)["codes"], ["SECOND"])

    def test_empty_codes_are_refused(self):
        for codes in ([], [""], "   "):
            with self.subTest(codes=codes):
                with self.assertRaises(delivery.DeliveryError):
                    delivery.record_delivery(self.item, codes)


class ReadDeliveryTests(DeliveryTestCase):
    def test_the_owner_can_read_the_code(self):
        delivery.record_delivery(self.item, ["user: a@b", "pass: 123"])
        response = self.read()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["data"]["codes"], ["user: a@b", "pass: 123"])

    def test_a_stranger_gets_404(self):
        delivery.record_delivery(self.item, ["CODE"])
        self.assertEqual(self.read(self.other).status_code, 404)

    def test_staff_gets_404_too(self):
        delivery.record_delivery(self.item, ["CODE"])
        self.other.is_staff = True
        self.other.save(update_fields=["is_staff"])
        self.assertEqual(self.read(self.other).status_code, 404)

    def test_anonymous_is_rejected(self):
        delivery.record_delivery(self.item, ["CODE"])
        self.assertIn(APIClient().get(f"/api/v1/shop/suppliers/items/{self.item.pk}/delivery/").status_code, (401, 403))

    def test_nothing_is_released_before_delivery(self):
        self.assertEqual(self.read().status_code, 404)

    def test_an_unpaid_order_releases_nothing(self):
        delivery.record_delivery(self.item, ["CODE"])
        Payment.objects.all().delete()
        self.assertEqual(self.read().status_code, 404)

    def test_a_nonexistent_item_is_404(self):
        self.assertEqual(
            self.client_for(self.user)
            .get("/api/v1/shop/suppliers/items/00000000-0000-0000-0000-000000000000/delivery/")
            .status_code,
            404,
        )

