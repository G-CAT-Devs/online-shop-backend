from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import MyWalletView, StaffWalletViewSet

app_name = "wallet"

router = DefaultRouter()
router.register("", MyWalletView, basename="my-wallet")
router.register("staff", StaffWalletViewSet, basename="staff-wallet")

urlpatterns = [
    path("", include(router.urls)),
]
