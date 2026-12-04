from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from shop.models import Category, InventoryMovement, Order, OrderIdempotency, Product


@override_settings(ROOT_URLCONF="shop.tests.urls", ALLOWED_HOSTS=["testserver"])
class ShopAPITestCase(APITestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.user = User.objects.create_user(username="buyer", password="a-strong-password")
        cls.other = User.objects.create_user(username="other", password="a-strong-password")
        cls.category = Category.objects.create(name="Digital", slug="digital")
        cls.hidden_category = Category.objects.create(name="Hidden", slug="hidden", is_active=False)
        cls.product = Product.objects.create(
            category=cls.category,
            name="License A",
            slug="license-a",
            kind=Product.Kind.LICENSE,
            price=Decimal("12.34"),
            currency="USD",
            stock_quantity=10,
            provider=Product.Provider.AIX,
            external_sku="sku-A",
        )
        cls.inactive_product = Product.objects.create(
            category=cls.category,
            name="Inactive",
            slug="inactive",
            kind=Product.Kind.LICENSE,
            price=Decimal("1.00"),
            currency="USD",
            stock_quantity=9,
            is_active=False,
        )
        cls.hidden_product = Product.objects.create(
            category=cls.hidden_category,
            name="Hidden category product",
            slug="hidden-product",
            kind=Product.Kind.SUBSCRIPTION,
            price=Decimal("1.00"),
            currency="USD",
            stock_quantity=9,
        )
        cls.irt_product = Product.objects.create(
            category=cls.category,
            name="IRT subscription",
            slug="irt-subscription",
            kind=Product.Kind.SUBSCRIPTION,
            price=Decimal("21000.00"),
            currency="IRT",
            stock_quantity=5,
        )
        cls.orders_url = reverse("shop:order-list")

    def authenticate(self, user=None):
        self.client.force_authenticate(user=user or self.user)

    def payload(self, product=None, quantity=1):
        return {"items": [{"product": str((product or self.product).pk), "quantity": quantity}]}

    def create(self, payload=None, key="order-1"):
        return self.client.post(
            self.orders_url,
            data=self.payload() if payload is None else payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY=key,
        )

    def detail_url(self, order):
        return reverse("shop:order-detail", args=[order.pk])

    def cancel_url(self, order):
        return reverse("shop:order-cancel", args=[order.pk])

    def test_public_catalog_excludes_inactive_products_and_categories(self):
        categories = self.client.get(reverse("shop:category-list"))
        self.assertEqual(categories.status_code, 200)
        self.assertEqual([x["id"] for x in categories.data["results"]], [str(self.category.pk)])
        products = self.client.get(reverse("shop:product-list"))
        self.assertEqual(products.status_code, 200)
        ids = {x["id"] for x in products.data["results"]}
        self.assertEqual(ids, {str(self.product.pk), str(self.irt_product.pk)})
        self.assertNotIn("provider", products.data["results"][0])
        for model, obj in (
            ("product", self.hidden_product),
            ("product", self.inactive_product),
            ("category", self.hidden_category),
        ):
            self.assertEqual(
                self.client.get(reverse(f"shop:{model}-detail", args=[obj.pk])).status_code, 404
            )

    def test_catalog_is_read_only_even_for_staff(self):
        self.user.is_staff = True
        self.user.save()
        self.authenticate()
        for route in ["category-list", "product-list"]:
            self.assertEqual(
                self.client.post(reverse(f"shop:{route}"), {}, format="json").status_code, 405
            )
        self.assertEqual(
            self.client.patch(
                reverse("shop:product-detail", args=[self.product.pk]), {}, format="json"
            ).status_code,
            405,
        )

    def test_safe_filtering_and_invalid_values(self):
        url = reverse("shop:product-list")
        response = self.client.get(url, {"category__slug": self.category.slug, "currency": "IRT"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([p["id"] for p in response.data["results"]], [str(self.irt_product.pk)])
        # Arbitrary field lookup input is ignored rather than interpreted as ORM syntax.
        response = self.client.get(url, {"is_active": "false", "ordering": "provider"})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(str(self.inactive_product.pk), {p["id"] for p in response.data["results"]})
        response = self.client.get(url, {"currency": "NOT-A-CURRENCY"})
        self.assertIn(response.status_code, (200, 400))
        if response.status_code == 200:
            self.assertEqual(response.data["results"], [])

    def test_authentication_required_for_all_order_operations(self):
        order = Order.objects.create(user=self.user, total_amount=Decimal("12.34"), currency="USD")
        for method, url in [
            ("get", self.orders_url),
            ("post", self.orders_url),
            ("get", self.detail_url(order)),
            ("post", self.cancel_url(order)),
        ]:
            self.assertIn(getattr(self.client, method)(url).status_code, (401, 403))

    def test_owner_isolation_for_list_detail_and_cancel(self):
        self.authenticate()
        first = self.create()
        order = Order.objects.get(pk=first.data["id"])
        self.authenticate(self.other)
        self.assertEqual(self.client.get(self.detail_url(order)).status_code, 404)
        self.assertEqual(self.client.post(self.cancel_url(order)).status_code, 404)
        self.assertEqual(self.client.get(self.orders_url).data["results"], [])
        order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PENDING)
        self.assertEqual(self.product.stock_quantity, 9)

    def test_create_snapshots_prices_and_replays_despite_catalog_changes(self):
        self.authenticate()
        response = self.create(self.payload(quantity=2))
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["status"], "pending")
        self.assertEqual(response.data["total_amount"], "24.68")
        self.assertEqual(response.data["currency"], "USD")
        order = Order.objects.get(pk=response.data["id"])
        item = order.items.get()
        self.assertEqual(
            (
                item.product_name,
                item.unit_price,
                item.total_price,
                item.provider,
                item.external_sku,
            ),
            ("License A", Decimal("12.34"), Decimal("24.68"), "aix", "sku-A"),
        )
        self.product.refresh_from_db()
        self.product.name = "Changed"
        self.product.price = Decimal("99.99")
        self.product.provider = Product.Provider.AKUNDING
        self.product.external_sku = "new-sku"
        self.product.is_active = False
        self.product.save()
        replay = self.create(self.payload(quantity=2))
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.data["id"], str(order.pk))
        self.assertEqual(replay.data["total_amount"], "24.68")
        item.refresh_from_db()
        self.assertEqual(
            (item.product_name, item.unit_price, item.provider, item.external_sku),
            ("License A", Decimal("12.34"), "aix", "sku-A"),
        )
        self.product.refresh_from_db()
        self.assertEqual((self.product.stock_quantity, self.product.committed_quantity), (8, 2))
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(InventoryMovement.objects.filter(kind="reservation").count(), 1)

    def test_mismatch_and_per_user_key_scope(self):
        self.authenticate()
        first = self.create()
        self.assertEqual(first.status_code, 201)
        mismatch = self.create(self.payload(quantity=2))
        self.assertEqual(mismatch.status_code, 409)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, 9)
        self.authenticate(self.other)
        other = self.create(self.payload(quantity=2))
        self.assertEqual(other.status_code, 201)
        self.assertNotEqual(first.data["id"], other.data["id"])
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, 7)

    def test_idempotency_is_order_independent_for_distinct_items(self):
        self.authenticate()
        another = Product.objects.create(
            category=self.category,
            name="Another",
            slug="another",
            kind="license",
            price=Decimal("2.00"),
            currency="USD",
            stock_quantity=3,
        )
        payload = {"items": self.payload()["items"] + self.payload(another, 2)["items"]}
        first = self.create(payload)
        replay = self.create({"items": list(reversed(payload["items"]))})
        self.assertEqual((first.status_code, replay.status_code), (201, 200))
        self.assertEqual(first.data["id"], replay.data["id"])

    def test_idempotency_key_required_and_bounded(self):
        self.authenticate()
        for key in [None, "", "bad key", "x" * 129, "\N{SNOWMAN}"]:
            with self.subTest(key=key):
                extra = {} if key is None else {"HTTP_IDEMPOTENCY_KEY": key}
                response = self.client.post(self.orders_url, self.payload(), format="json", **extra)
                self.assertEqual(response.status_code, 400)
        self.assertFalse(Order.objects.exists())
        self.assertFalse(OrderIdempotency.objects.exists())

    def test_invalid_item_inputs_and_client_controlled_fields_are_rejected(self):
        self.authenticate()
        bad_payloads = [
            {},
            {"items": []},
            self.payload(quantity=-1),
            self.payload(quantity=0),
            self.payload(quantity=1.0),
            self.payload(quantity=True),
            self.payload(quantity="1.5"),
            self.payload(quantity=2147483648),
            {"items": [{"product": "bad-uuid", "quantity": 1}]},
            {"items": [{"product": str(uuid4()), "quantity": 1}]},
            {"items": self.payload()["items"] * 2},
            {**self.payload(), "status": "paid"},
            {**self.payload(), "total_amount": "0.01"},
            {**self.payload(), "currency": "IRT"},
            {"items": [{**self.payload()["items"][0], "unit_price": "0.01"}]},
        ]
        for index, payload in enumerate(bad_payloads):
            with self.subTest(payload=payload):
                self.assertEqual(self.create(payload, key=f"invalid-{index}").status_code, 400)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, 10)
        self.assertFalse(Order.objects.exists())
        self.assertFalse(OrderIdempotency.objects.exists())

    def test_hidden_products_cannot_be_ordered(self):
        self.authenticate()
        for index, product in enumerate([self.inactive_product, self.hidden_product]):
            self.assertEqual(
                self.create(self.payload(product), key=f"hidden-{index}").status_code, 400
            )
            product.refresh_from_db()
            self.assertEqual(product.stock_quantity, 9)

    def test_shortage_rolls_back_every_line_and_key_can_be_retried(self):
        self.authenticate()
        another = Product.objects.create(
            category=self.category,
            name="Another",
            slug="another",
            kind="license",
            price=Decimal("2.00"),
            currency="USD",
            stock_quantity=1,
        )
        payload = {"items": self.payload(quantity=3)["items"] + self.payload(another, 2)["items"]}
        self.assertEqual(self.create(payload).status_code, 400)
        self.product.refresh_from_db()
        another.refresh_from_db()
        self.assertEqual((self.product.stock_quantity, another.stock_quantity), (10, 1))
        self.assertFalse(Order.objects.exists())
        self.assertFalse(OrderIdempotency.objects.exists())
        self.assertFalse(InventoryMovement.objects.exists())
        another.stock_quantity = 2
        another.save()
        self.assertEqual(self.create(payload).status_code, 201)

    def test_mixed_currency_rolls_back(self):
        self.authenticate()
        payload = {
            "items": self.payload(quantity=2)["items"] + self.payload(self.irt_product)["items"]
        }
        self.assertEqual(self.create(payload).status_code, 400)
        self.product.refresh_from_db()
        self.irt_product.refresh_from_db()
        self.assertEqual((self.product.stock_quantity, self.irt_product.stock_quantity), (10, 5))
        self.assertFalse(Order.objects.exists())

    def test_order_is_read_only_and_cancellation_restores_stock_once(self):
        self.authenticate()
        response = self.create(self.payload(quantity=3))
        order = Order.objects.get(pk=response.data["id"])
        for method in ("patch", "put", "delete"):
            self.assertEqual(
                getattr(self.client, method)(self.detail_url(order), {}, format="json").status_code,
                405,
            )
        self.assertEqual(self.client.post(self.cancel_url(order)).status_code, 200)
        self.assertEqual(self.client.post(self.cancel_url(order)).status_code, 409)
        order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(order.status, "cancelled")
        self.assertEqual((self.product.stock_quantity, self.product.committed_quantity), (10, 0))
        self.assertEqual(
            InventoryMovement.objects.filter(kind="cancellation", order=order).count(), 1
        )
        replay = self.create(self.payload(quantity=3))
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.data["status"], "cancelled")
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, 10)

    def test_cannot_cancel_payment_pending_paid_or_fulfilled(self):
        self.authenticate()
        response = self.create()
        order = Order.objects.get(pk=response.data["id"])
        for state in ["payment_pending", "paid", "fulfilled"]:
            Order.objects.filter(pk=order.pk).update(status=state)
            self.assertEqual(self.client.post(self.cancel_url(order)).status_code, 409)
        self.product.refresh_from_db()
        self.assertEqual((self.product.stock_quantity, self.product.committed_quantity), (9, 1))
        self.assertFalse(InventoryMovement.objects.filter(kind="cancellation").exists())

    def test_cancellation_rolls_back_when_inventory_ledger_inconsistent(self):
        self.authenticate()
        order = Order.objects.get(pk=self.create().data["id"])
        Product.objects.filter(pk=self.product.pk).update(committed_quantity=0)
        self.assertEqual(self.client.post(self.cancel_url(order)).status_code, 409)
        order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(order.status, "pending")
        self.assertEqual(self.product.stock_quantity, 9)

    def test_service_rejects_bad_items_even_if_called_directly(self):
        from rest_framework.exceptions import ValidationError

        from shop.services import create_order

        for quantity in (-2, 0, True, 1.0):
            with self.subTest(quantity=quantity), self.assertRaises(ValidationError):
                create_order(
                    user=self.user,
                    items=[{"product": self.product.pk, "quantity": quantity}],
                    key="invalid",
                )
        self.product.refresh_from_db()
        self.assertEqual((self.product.stock_quantity, self.product.committed_quantity), (10, 0))
        self.assertFalse(OrderIdempotency.objects.exists())

    def test_reservation_exception_rolls_back_stock_and_claim(self):
        self.authenticate()
        with patch(
            "shop.services.InventoryMovement.objects.create", side_effect=RuntimeError("failure")
        ):
            with self.assertRaises(RuntimeError):
                # Invoke the service directly to observe rollback without the project's 500 handler.
                from shop.services import create_order

                create_order(
                    user=self.user, items=[{"product": self.product.pk, "quantity": 2}], key="fails"
                )
        self.product.refresh_from_db()
        self.assertEqual((self.product.stock_quantity, self.product.committed_quantity), (10, 0))
        self.assertFalse(Order.objects.exists())
        self.assertFalse(OrderIdempotency.objects.exists())
