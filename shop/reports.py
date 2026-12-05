"""Staff-only sales reporting for the shop."""

from decimal import Decimal

from django.db.models import Count, F, Max, Q, Sum, Value
from django.db.models.functions import Coalesce, TruncDate
from django.utils import timezone
from rest_framework.permissions import IsAdminUser, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import InventoryMovement, Order, OrderItem, Product


def _paid_orders():
    """Only orders whose payment was verified count as sales."""
    return Order.objects.filter(status__in=[Order.Status.PAID, Order.Status.FULFILLED])


class SalesOverviewView(APIView):
    """GET /api/v1/shop/admin/stats/ - sales, orders and catalog summary."""

    permission_classes = [IsAuthenticated, IsAdminUser]

    def get(self, request):
        paid = _paid_orders()
        totals = paid.aggregate(
            orders=Count("id"),
            revenue_usd=Coalesce(
                Sum("total_amount", filter=Q(currency="USD")), Value(Decimal("0"))
            ),
            revenue_irt=Coalesce(
                Sum("total_amount", filter=Q(currency="IRT")), Value(Decimal("0"))
            ),
        )
        statuses = dict(Order.objects.values_list("status").annotate(count=Count("id")))
        sold = (
            OrderItem.objects.filter(
                order__status__in=[Order.Status.PAID, Order.Status.FULFILLED]
            )
            .values("product_name", "provider")
            .annotate(units=Sum("quantity"), revenue=Sum("total_price"))
            .order_by("-units")[:20]
        )
        catalog = Product.objects.aggregate(
            products=Count("id"),
            active=Count("id", filter=Q(is_active=True)),
            in_stock=Count("id", filter=Q(is_active=True, stock_quantity__gt=0)),
            low_stock=Count(
                "id",
                filter=Q(is_active=True, stock_quantity__gt=0, stock_quantity__lte=F("committed_quantity")),
            ),
        )
        pending_reconcile = 0
        try:
            from shop_payments.models import Payment

            pending_reconcile = Payment.objects.filter(status=Payment.Status.RECONCILE).count()
        except Exception:  # pragma: no cover - payments app is optional at import time
            pending_reconcile = 0
        return Response(
            {
                "sales": {
                    "paid_orders": totals["orders"],
                    "revenue_usd": totals["revenue_usd"],
                    "revenue_irt": totals["revenue_irt"],
                },
                "orders_by_status": statuses,
                "top_selling_products": list(sold),
                "catalog": catalog,
                "payments_requiring_reconciliation": pending_reconcile,
            }
        )


class SalesDailyView(APIView):
    """GET /api/v1/shop/admin/stats/daily/?days=30 - daily paid revenue."""

    permission_classes = [IsAuthenticated, IsAdminUser]

    def get(self, request):
        try:
            days = min(max(int(request.query_params.get("days", 30)), 1), 365)
        except (TypeError, ValueError):
            days = 30
        since = timezone.now() - timezone.timedelta(days=days)
        rows = (
            _paid_orders()
            .filter(created_at__gte=since)
            .annotate(day=TruncDate("created_at"))
            .values("day", "currency")
            .annotate(orders=Count("id"), revenue=Sum("total_amount"))
            .order_by("day", "currency")
        )
        return Response(
            [
                {
                    "date": row["day"],
                    "currency": row["currency"],
                    "orders": row["orders"],
                    "revenue": row["revenue"],
                }
                for row in rows
            ]
        )


class StockReportView(APIView):
    """GET /api/v1/shop/admin/stock/ - active products with stock state."""

    permission_classes = [IsAuthenticated, IsAdminUser]

    def get(self, request):
        only_available = request.query_params.get("available") in ("1", "true", "True")
        queryset = Product.objects.filter(is_active=True).select_related("category")
        if only_available:
            queryset = queryset.filter(stock_quantity__gt=0)
        queryset = queryset.order_by("stock_quantity", "name")
        return Response(
            [
                {
                    "id": product.pk,
                    "name": product.name,
                    "category": product.category.name,
                    "provider": product.provider,
                    "price": product.price,
                    "currency": product.currency,
                    "stock_quantity": product.stock_quantity,
                    "committed_quantity": product.committed_quantity,
                    "available": product.stock_quantity > 0,
                    "last_adjustment": InventoryMovement.objects.filter(product=product)
                    .aggregate(last=Max("created_at"))["last"],
                }
                for product in queryset[:500]
            ]
        )
