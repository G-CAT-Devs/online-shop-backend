from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from shop.models import Category, Order, OrderItem, Product


@override_settings(ROOT_URLCONF="shop.tests.urls", ALLOWED_HOSTS=["testserver"])
class AdminReportTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.user = User.objects.create_user(username="report-buyer")
        cls.staff = User.objects.create_user(username="report-staff", is_staff=True)
        category = Category.objects.create(name="Digital", slug="digital")
        cls.product = Product.objects.create(
            category=category,
            name="License A",
            slug="license-a",
            kind="license",
            price=Decimal("10.00"),
            currency="USD",
            stock_quantity=5,
        )
        cls.paid = Order.objects.create(
            user=cls.user, status="paid", total_amount=Decimal("20.00"), currency="USD"
        )
        OrderItem.objects.create(
            order=cls.paid,
            product=cls.product,
            product_name="License A",
            quantity=2,
            unit_price=Decimal("10.00"),
            total_price=Decimal("20.00"),
            provider="internal",
        )
        cls.pending = Order.objects.create(
            user=cls.user, status="pending", total_amount=Decimal("30.00"), currency="USD"
        )

    def test_reports_require_staff(self):
        self.client.force_authenticate(self.user)
        for name in ("shop:admin-stats", "shop:admin-stats-daily", "shop:admin-stock"):
            with self.subTest(name=name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 403)

    def test_overview_counts_only_paid_orders_as_sales(self):
        self.client.force_authenticate(self.staff)
        response = self.client.get(reverse("shop:admin-stats"))
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        self.assertEqual(data["sales"]["paid_orders"], 1)
        self.assertEqual(Decimal(data["sales"]["revenue_usd"]), Decimal("20.00"))
        self.assertEqual(data["orders_by_status"]["pending"], 1)
        self.assertEqual(data["top_selling_products"][0]["units"], 2)
        self.assertEqual(data["catalog"]["products"], 1)

    def test_daily_report_and_stock_report(self):
        self.client.force_authenticate(self.staff)
        daily = self.client.get(reverse("shop:admin-stats-daily"), {"days": 7})
        self.assertEqual(daily.status_code, 200)
        rows = daily.json()["data"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(Decimal(rows[0]["revenue"]), Decimal("20.00"))

        stock = self.client.get(reverse("shop:admin-stock"), {"available": "true"})
        self.assertEqual(stock.status_code, 200)
        rows = stock.json()["data"]
        self.assertEqual(rows[0]["name"], "License A")
        self.assertTrue(rows[0]["available"])
