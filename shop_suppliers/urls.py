from django.urls import path

from .views import OwnerDeliveryView

app_name = "shop_suppliers"

urlpatterns = [
    path("items/<uuid:order_item_id>/delivery/", OwnerDeliveryView.as_view(), name="delivery"),
]
