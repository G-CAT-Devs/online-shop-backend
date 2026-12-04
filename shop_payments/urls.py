from django.urls import path

from . import views

app_name = "shop_payments"
urlpatterns = [
    path("initiate/", views.initiate, name="initiate"),
    path("zarinpal/callback/", views.zarinpal_callback, name="zarinpal_callback"),
    path("nowpayments/ipn/", views.nowpayments_ipn, name="nowpayments_ipn"),
]
