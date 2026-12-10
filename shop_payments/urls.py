from django.urls import path

from . import views

app_name = "shop_payments"
urlpatterns = [
    path("methods/", views.payment_methods, name="methods"),
    path("initiate/", views.initiate, name="initiate"),
    path("telegram/stars/confirm/", views.telegram_stars_confirm, name="telegram_stars_confirm"),
    path("packpay/callback/", views.packpay_callback, name="packpay_callback"),
    path("zarinpal/callback/", views.zarinpal_callback, name="zarinpal_callback"),
    path("nowpayments/ipn/", views.nowpayments_ipn, name="nowpayments_ipn"),
]
