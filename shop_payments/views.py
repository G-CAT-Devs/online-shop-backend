import hmac
import uuid

from django.conf import settings
from django.db import transaction
from django.http import RawPostDataException
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from rest_framework import permissions
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from shop.models import Order

from . import configuration, methods, security, services
from .models import PaymentAudit


def _error(exc):
    return Response({"detail": exc.detail}, status=exc.code)


@transaction.non_atomic_requests
@never_cache
@api_view(["GET"])
@permission_classes([permissions.IsAuthenticated])
def payment_methods(request):
    """Payment options for one of the caller's own orders.

    Read-only and cheap: no gateway is contacted, no order is reserved. It exists
    so a client can offer PackPay, crypto and Telegram Stars side by side with
    the same underlying value.
    """
    order_id = request.query_params.get("order_id")
    if not order_id:
        return Response({"detail": "order_id is required."}, status=400)
    try:
        order_id = uuid.UUID(str(order_id))
    except (ValueError, TypeError, AttributeError):
        return Response({"detail": "Invalid order_id."}, status=400)

    order = Order.objects.filter(pk=order_id, user=request.user).first()
    if order is None:
        return Response({"detail": "Order not found."}, status=404)
    if order.status not in ("pending", "payment_pending"):
        return Response({"detail": "Order is not payable."}, status=409)

    try:
        data = methods.available_methods(order)
    except Exception:  # noqa: BLE001 - a rate outage must not 500 the client
        return Response({"detail": "Payment methods are unavailable right now."}, status=503)
    return Response(data)


@transaction.non_atomic_requests
@never_cache
@api_view(["POST"])
@permission_classes([permissions.IsAuthenticated])
def initiate(request):
    if not isinstance(request.data, dict) or not set(request.data) <= {"order_id", "method"}:
        return Response({"detail": "Only order_id and method are accepted."}, status=400)
    if "order_id" not in request.data:
        return Response({"detail": "order_id is required."}, status=400)
    try:
        order_id = uuid.UUID(str(request.data["order_id"]))
    except (ValueError, TypeError, AttributeError):
        return Response({"detail": "Invalid order_id."}, status=400)
    method = request.data.get("method")
    if method is not None and (not isinstance(method, str) or len(method) > 32):
        return Response({"detail": "Invalid method."}, status=400)
    try:
        data, created = services.initiate(request.user, order_id, method=method)
    except services.PaymentError as exc:
        return _error(exc)
    return Response(data, status=201 if created else 200)


@transaction.non_atomic_requests
@never_cache
@api_view(["GET"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@sensitive_variables("request")
def zarinpal_callback(request):
    if (
        len(request.query_params.getlist("Authority")) != 1
        or len(request.query_params.getlist("Status")) != 1
    ):
        return Response({"detail": "Invalid callback."}, status=400)
    try:
        result = services.zarinpal_callback(
            request.query_params["Authority"], request.query_params["Status"]
        )
    except services.PaymentError as exc:
        return _error(exc)
    return Response(result)


@transaction.non_atomic_requests
@never_cache
@api_view(["GET"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@sensitive_variables("request")
def packpay_callback(request):
    """Bank return for PackPay: GET ?reference_code=...

    Unauthenticated by nature (the bank redirects the customer's browser). The
    owner, price and currency are read from the stored payment, never from the
    query string.
    """
    codes = request.query_params.getlist("reference_code")
    if len(codes) != 1:
        return Response({"detail": "Invalid callback."}, status=400)
    try:
        result = services.packpay_callback(codes[0])
    except services.PaymentError as exc:
        return _error(exc)
    return Response(result)


@transaction.non_atomic_requests
@never_cache
@sensitive_post_parameters()
@api_view(["POST"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@sensitive_variables("service_token", "request", "data")
def telegram_stars_confirm(request):
    """Called by the Telegram bot after ``successful_payment``.

    Not a customer endpoint: it requires the bot service token, and every value
    it reports is checked against the frozen quote by the service.
    """
    expected = getattr(settings, "SHOP_BOT_SERVICE_TOKEN", "") or ""
    provided = request.headers.get("X-Bot-Token", "")
    if not expected or not provided or not hmac.compare_digest(str(expected), str(provided)):
        return Response({"detail": "Not authorised."}, status=401)

    data = request.data if isinstance(request.data, dict) else {}
    if not set(data) <= {"payment_id", "charge_id", "total_amount", "currency"}:
        return Response({"detail": "Unexpected field."}, status=400)
    if set(data) - {"currency"} != {"payment_id", "charge_id", "total_amount"}:
        return Response(
            {"detail": "payment_id, charge_id and total_amount are required."}, status=400
        )
    try:
        payment_id = uuid.UUID(str(data.get("payment_id")))
    except (ValueError, TypeError, AttributeError):
        return Response({"detail": "Invalid payment_id."}, status=400)

    try:
        result = services.confirm_telegram_stars(
            payment_id=payment_id,
            charge_id=data.get("charge_id"),
            total_amount=data.get("total_amount"),
            currency=data.get("currency") or "XTR",
            service_token=expected,
        )
    except services.PaymentError as exc:
        return _error(exc)
    return Response(result)


@transaction.non_atomic_requests
@never_cache
@sensitive_post_parameters()
@api_view(["POST"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@sensitive_variables("config", "request", "body", "data")
def nowpayments_ipn(request):
    try:
        config = configuration.nowpayments()
    except configuration.GatewayNotConfigured:
        return Response({"detail": "Gateway unavailable."}, status=503)
    try:
        # Reject oversized input before the WSGI server materializes the entire body.
        length = request.META.get("CONTENT_LENGTH")
        if length and (not length.isdigit() or int(length) > 65536):
            raise ValueError("invalid content length")
        body = request._request.read(65537)
        data = security.verify_ipn(body, request.headers.get("x-nowpayments-sig"), config["ipn_secret"])
    except (ValueError, RawPostDataException):
        PaymentAudit.objects.create(event="nowpayments_invalid_signature_or_json")
        return Response({"detail": "Invalid notification."}, status=400)
    try:
        result = services.nowpayments_ipn(data)
    except services.PaymentError as exc:
        return _error(exc)
    return Response(result)
