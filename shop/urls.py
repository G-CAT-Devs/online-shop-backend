from django.urls import path
from rest_framework.routers import DefaultRouter

from . import bot_api
from .reports import SalesDailyView, SalesOverviewView, StockReportView
from .views import CategoryViewSet, OrderViewSet, ProductViewSet

app_name = "shop"

router = DefaultRouter()
router.register("categories", CategoryViewSet, basename="category")
router.register("products", ProductViewSet, basename="product")
router.register("orders", OrderViewSet, basename="order")

urlpatterns = [
    path("admin/stats/", SalesOverviewView.as_view(), name="admin-stats"),
    path("admin/stats/daily/", SalesDailyView.as_view(), name="admin-stats-daily"),
    path("admin/stock/", StockReportView.as_view(), name="admin-stock"),
    path("fx/", bot_api.fx_rate, name="fx-rate"),
    *router.urls,
]

# Mounted separately at /api/v1/bot/ — see config/urls.py.
bot_urlpatterns = [
    path("session/", bot_api.bot_session, name="bot-session"),
]
