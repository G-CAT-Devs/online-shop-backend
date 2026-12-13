"""Order-first locking, conservative financial state transitions, and reconciliation."""

import logging
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from shop.models import Order

from . import configuration, gateways, quotes, registry
from .models import Payment, PaymentAudit

logger = logging.getLogger(__name__)


class PaymentError(Exception):
    def __init__(self, detail, code=409):
        self.detail = detail
        self.code = code
        super().__init__(detail)


def _audit(payment, event):
    PaymentAudit.objects.create(payment=payment, event=event)


def _method_is_available(method):
    """A method may only be started when its gateway is actually configured."""
    from . import methods as methods_module

    try:
        spec = registry.get(method)
    except registry.UnknownGateway:
        if method == "telegram_stars":
            return methods_module._stars_available()
        return False
    try:
        spec.config()
    except configuration.GatewayNotConfigured:
        return False
    return True


def _quote_fields(quote):
    """The quote columns, empty when the client did not choose a method."""
    if quote is None:
        return {}
    return {
        "charge_amount": quote.charge_amount,
        "charge_currency": quote.charge_currency,
        "quoted_rate": quote.rate,
        "quoted_at": timezone.now(),
        "quote_expires_at": quote.expires_at,
    }


def _money(order):
    try:
        amount = Decimal(order.total_amount)
        currency = order.currency
        if not amount.is_finite() or amount <= 0 or currency not in ("IRT", "USD"):
            raise ValueError
        unit = Decimal("1") if currency == "IRT" else Decimal("0.01")
        if amount.quantize(unit) != amount:
            raise ValueError
        return amount, currency
    except (ValueError, InvalidOperation, TypeError):
        raise PaymentError("Order amount or currency is invalid.", 409) from None


def _config(provider):
    try:
        spec = registry.get(provider)
    except registry.UnknownGateway:
        raise PaymentError("Payment gateway is unavailable or not configured.", 503) from None
    try:
        return spec.config()
    except configuration.GatewayNotConfigured:
        raise PaymentError("Payment gateway is unavailable or not configured.", 503) from None


def _response(payment, config):
    result = {
        "payment_id": str(payment.id),
        "order_id": str(payment.order_id),
        "provider": payment.provider,
        "status": payment.status,
        "amount": str(payment.amount),
        "currency": payment.currency,
    }
    if payment.status == Payment.Status.PENDING:
        result.update(registry.get(payment.provider).describe(payment, config))
    return result


def _lock_pair(payment_id):
    # All payment transitions follow this order to avoid lock-order inversions.
    order_id = Payment.objects.values_list("order_id", flat=True).get(pk=payment_id)
    order = Order.objects.select_for_update().get(pk=order_id)
    payment = Payment.objects.select_for_update().get(pk=payment_id)
    return order, payment


def _mark_reconcile(payment_id, event, expected_status=None):
    with transaction.atomic():
        _order, payment = _lock_pair(payment_id)
        if payment.status != Payment.Status.PAID and (
            expected_status is None or payment.status == expected_status
        ):
            payment.status = Payment.Status.RECONCILE
            payment.save(update_fields=["status", "updated_at"])
        _audit(payment, event)


@sensitive_variables("config")
def initiate(user, order_id, method=None):
    """Start a payment for an order.

    ``method`` is optional so existing clients keep working: without it the
    gateway is chosen from the order currency (the historical behaviour). With
    it, the customer picks explicitly and nothing falls back silently.

    Whatever the method, the quote is frozen on the payment *before* the gateway
    is contacted, so the amount the customer saw is the amount they owe.
    """
    with transaction.atomic():
        order = Order.objects.select_for_update().filter(pk=order_id, user=user).first()
        if not order:
            raise PaymentError("Order not found.", 404)
        existing = Payment.objects.select_for_update().filter(order=order).first()
        if existing:
            if existing.status in (Payment.Status.CREATING, Payment.Status.RECONCILE, "verifying"):
                raise PaymentError("Payment is in progress or requires reconciliation.", 409)
            if order.status not in ("payment_pending", "paid", "fulfilled"):
                raise PaymentError("Payment and order require reconciliation.", 409)
            return _response(existing, _config(existing.provider)), False
        if order.status != "pending":
            raise PaymentError("Order is not payable.", 409)
        amount, currency = _money(order)

        if method is None:
            try:
                provider = registry.provider_for_currency(currency)
            except registry.NoGatewayConfigured:
                raise PaymentError(
                    "Payment gateway is unavailable or not configured.", 503
                ) from None
            except registry.UnknownGateway:
                raise PaymentError("No gateway can settle this order currency.", 409) from None
            quote = None
        else:
            provider = method
            if not _method_is_available(provider):
                raise PaymentError("That payment method is not available.", 409)
            try:
                quote = quotes.quote_for_method(provider, amount, currency)
            except quotes.QuoteUnavailable as exc:
                raise PaymentError(f"This payment method is unavailable: {exc}", 409) from None

        config = _config(provider)  # No reservation or network if disabled/placeholder.
        changed = Order.objects.filter(
            pk=order.pk, user=user, status="pending", total_amount=amount, currency=currency
        ).update(status="payment_pending")
        if changed != 1:
            raise PaymentError("Order is no longer payable.", 409)
        payment = Payment.objects.create(
            order=order, provider=provider, amount=amount, currency=currency,
            **_quote_fields(quote),
        )
        _audit(payment, "initiation_reserved")

    # Nothing that can contact a gateway runs while the order lock is held.
    try:
        details = registry.get(provider).create(payment, config)
    except gateways.GatewayUncertain:
        _mark_reconcile(payment.pk, "initiation_uncertain", Payment.Status.CREATING)
        raise PaymentError("Gateway outcome uncertain; reconciliation required.", 503) from None

    try:
        with transaction.atomic():
            order, payment = _lock_pair(payment.pk)
            if (
                payment.status != Payment.Status.CREATING
                or order.status != "payment_pending"
                or order.total_amount != payment.amount
                or order.currency != payment.currency
            ):
                # Store trusted provider id for manual reconciliation even on local conflict.
                for key, value in details.items():
                    setattr(payment, key, value)
                payment.status = Payment.Status.RECONCILE
                payment.save()
                _audit(payment, "initiation_order_conflict")
                conflict = True
            else:
                for key, value in details.items():
                    setattr(payment, key, value)
                payment.status = Payment.Status.PENDING
                payment.save()
                _audit(payment, "initiation_created")
                conflict = False
    except IntegrityError:
        _mark_reconcile(payment.pk, "provider_id_conflict")
        raise PaymentError("Provider identifier conflict; reconciliation required.", 503) from None
    if conflict:
        raise PaymentError("Order changed; reconciliation required.", 409)
    return _response(payment, config), True


@sensitive_variables("config")
def zarinpal_callback(authority, callback_status):
    if not isinstance(authority, str) or len(authority) > 128:
        raise PaymentError("Invalid callback.", 400)
    payment = Payment.objects.filter(
        provider=Payment.Provider.ZARINPAL, provider_payment_id=authority
    ).first()
    if not payment:
        raise PaymentError("Payment not found.", 404)
    config = _config(Payment.Provider.ZARINPAL)
    if callback_status != "OK":
        _audit(payment, "zarinpal_callback_not_ok")
        raise PaymentError("Payment not verified; reconciliation may be required.", 400)
    with transaction.atomic():
        order, payment = _lock_pair(payment.pk)
        if payment.status == Payment.Status.PAID:
            _audit(payment, "zarinpal_replay")
            return {"status": "paid"}
        if payment.status == "verifying":
            raise PaymentError("Verification in progress.", 503)
        if (
            order.status != "payment_pending"
            or order.currency != "IRT"
            or order.total_amount != payment.amount
        ):
            payment.status = Payment.Status.RECONCILE
            payment.save(update_fields=["status", "updated_at"])
            _audit(payment, "zarinpal_order_conflict")
            conflict = True
        else:
            payment.status = "verifying"
            payment.save(update_fields=["status", "updated_at"])
            _audit(payment, "zarinpal_verify_started")
            conflict = False
    if conflict:
        raise PaymentError("Order changed; reconciliation required.", 409)
    try:
        reference = gateways.verify_zarinpal(payment, config)
    except gateways.GatewayUncertain:
        _mark_reconcile(payment.pk, "zarinpal_verify_uncertain", "verifying")
        raise PaymentError("Verification uncertain; reconciliation required.", 503) from None
    return _finish(payment.pk, reference, "zarinpal_verified", expected_status="verifying")


@sensitive_variables("config")
def packpay_callback(reference_code):
    """Bank callback for PackPay.

    The callback is unauthenticated: owner, price and currency always come from
    the stored payment, never from the query string.

    A definitively failed purchase (the provider says so) leaves the payment
    pending, so the customer can retry the same payment link, exactly like the
    ZarinPal ``Status=NOK`` path. An ambiguous answer goes to reconciliation.
    """
    if not isinstance(reference_code, str) or not reference_code.isdigit():
        raise PaymentError("Invalid callback.", 400)
    if len(reference_code) > 64:
        raise PaymentError("Invalid callback.", 400)
    payment = Payment.objects.filter(
        provider=Payment.Provider.PACKPAY, provider_payment_id=reference_code
    ).first()
    if not payment:
        raise PaymentError("Payment not found.", 404)
    config = _config(Payment.Provider.PACKPAY)
    with transaction.atomic():
        order, payment = _lock_pair(payment.pk)
        if payment.status == Payment.Status.PAID:
            _audit(payment, "packpay_replay")
            return {"status": "paid"}
        if payment.status == "verifying":
            raise PaymentError("Verification in progress.", 503)
        if (
            order.status != "payment_pending"
            or order.currency != "IRT"
            or order.total_amount != payment.amount
        ):
            payment.status = Payment.Status.RECONCILE
            payment.save(update_fields=["status", "updated_at"])
            _audit(payment, "packpay_order_conflict")
            conflict = True
        else:
            payment.status = "verifying"
            payment.save(update_fields=["status", "updated_at"])
            _audit(payment, "packpay_verify_started")
            conflict = False
    if conflict:
        raise PaymentError("Order changed; reconciliation required.", 409)
    try:
        reference = gateways.verify_packpay(payment, config)
    except gateways.GatewayRejected:
        # The bank says the purchase failed and no money moved. Put the payment
        # back to pending so the customer can try the same link again.
        with transaction.atomic():
            _order, payment = _lock_pair(payment.pk)
            if payment.status == "verifying":
                payment.status = Payment.Status.PENDING
                payment.save(update_fields=["status", "updated_at"])
            _audit(payment, "packpay_verify_rejected")
        raise PaymentError("پرداخت ناموفق بود؛ می‌توانید دوباره تلاش کنید.", 400) from None
    except gateways.GatewayUncertain:
        _mark_reconcile(payment.pk, "packpay_verify_uncertain", "verifying")
        raise PaymentError("Verification uncertain; reconciliation required.", 503) from None
    return _finish(payment.pk, reference, "packpay_verified", expected_status="verifying")


@sensitive_variables("service_token")
def confirm_telegram_stars(*, payment_id, charge_id, total_amount, currency, service_token):
    """The bot reports a Stars payment that Telegram already took.

    Trust model: the customer cannot reach this endpoint (it needs the bot
    service token), and the bot is only a reporter — every number it sends is
    checked against the frozen quote before the order moves.

    Idempotent on the Telegram charge id: a redelivered update must not
    double-credit, and the same charge id may never be reused for another payment.
    """
    if not isinstance(charge_id, str) or not charge_id or len(charge_id) > 128:
        raise PaymentError("Invalid charge id.", 400)
    if currency != "XTR":
        raise PaymentError("Only XTR payments can be confirmed here.", 400)

    payment = Payment.objects.filter(pk=payment_id, provider=Payment.Provider.TELEGRAM_STARS).first()
    if payment is None:
        raise PaymentError("Payment not found.", 404)

    if payment.status == Payment.Status.PAID:
        _audit(payment, "telegram_stars_replay")
        return {"status": "paid"}

    # The amount must be exactly what the customer was quoted.
    try:
        paid = Decimal(str(total_amount))
    except (InvalidOperation, TypeError, ValueError):
        raise PaymentError("Invalid amount.", 400) from None
    if not paid.is_finite() or payment.charge_amount is None:
        raise PaymentError("Payment has no frozen quote.", 409)
    if payment.charge_currency != "XTR" or paid != payment.charge_amount:
        _mark_reconcile(payment.pk, "telegram_stars_amount_mismatch")
        raise PaymentError("The paid amount does not match the quote.", 409)

    if Payment.objects.filter(
        provider=Payment.Provider.TELEGRAM_STARS, reference=charge_id
    ).exclude(pk=payment.pk).exists():
        _mark_reconcile(payment.pk, "telegram_stars_charge_reused")
        raise PaymentError("That charge id is already used for another payment.", 409)

    return _finish(payment.pk, charge_id, "telegram_stars_confirmed")


def _same_order(payment, data):
    return (
        str(data.get("payment_id")) == payment.provider_payment_id
        and str(data.get("order_id")) == str(payment.order_id)
        and data.get("price_currency") == "usd"
        and data.get("pay_currency") == payment.pay_currency
        and gateways._decimal(data.get("price_amount")) == payment.amount
        and gateways._decimal(data.get("pay_amount")) == gateways._decimal(payment.pay_amount)
    )


def _full_payment(payment, data):
    return (
        _same_order(payment, data)
        and data.get("payment_status") == "finished"
        and gateways._decimal(data.get("actually_paid")) == gateways._decimal(payment.pay_amount)
        # Unverified provider semantics: explicit operator opt-in and sandbox signoff required.
        and gateways._decimal(data.get("actually_paid_at_fiat")) == payment.amount
    )


@sensitive_variables("config")
def nowpayments_ipn(data):
    try:
        order_id = data.get("order_id")
        if not isinstance(order_id, str) or len(order_id) != 36:
            raise ValueError
        payment = Payment.objects.filter(
            order_id=order_id, provider=Payment.Provider.NOWPAYMENTS
        ).first()
    except (ValueError, TypeError, InvalidOperation, ValidationError):
        raise PaymentError("Invalid notification.", 400) from None
    if not payment:
        raise PaymentError("Payment not found.", 404)
    config = _config(Payment.Provider.NOWPAYMENTS)
    if not payment.provider_payment_id:
        _audit(payment, "nowpayments_ipn_before_create")
        raise PaymentError("Payment creation in progress; retry later.", 503)
    try:
        matches = _same_order(payment, data)
    except ValueError:
        matches = False
    if not matches:
        _audit(payment, "nowpayments_ipn_mismatch")
        raise PaymentError("Notification does not match the payment.", 400)
    if data.get("payment_status") != "finished":
        _audit(payment, "nowpayments_ipn_not_finished")
        return {"status": "pending"}
    try:
        complete = _full_payment(payment, data)
    except ValueError:
        complete = False
    if not complete:
        _mark_reconcile(payment.pk, "nowpayments_ipn_amount_mismatch")
        raise PaymentError("Settlement amount requires reconciliation.", 400)
    if payment.status == Payment.Status.PAID:
        _audit(payment, "nowpayments_replay")
        return {"status": "paid"}
    try:
        verified = gateways.get_nowpayments(payment, config)
    except gateways.GatewayUncertain:
        _mark_reconcile(payment.pk, "nowpayments_verify_uncertain")
        raise PaymentError("Gateway verification unavailable.", 503) from None
    try:
        verified_complete = _full_payment(payment, verified)
    except ValueError:
        verified_complete = False
    if not verified_complete:
        _mark_reconcile(payment.pk, "nowpayments_verify_mismatch")
        raise PaymentError("Provider verification requires reconciliation.", 409)
    if getattr(settings, "SHOP_PAYMENTS_NOWPAYMENTS_AUTO_SETTLE_APPROVED", False) is not True:
        _mark_reconcile(payment.pk, "nowpayments_manual_approval_required")
        return {"status": "reconcile"}
    return _finish(payment.pk, payment.provider_payment_id, "nowpayments_verified")


def _finish(payment_id, reference, event, expected_status=None):
    with transaction.atomic():
        order, payment = _lock_pair(payment_id)
        if payment.status == Payment.Status.PAID:
            _audit(payment, "payment_replay")
            return {"status": "paid"}
        if payment.reference and payment.reference != reference:
            payment.status = Payment.Status.RECONCILE
            payment.save(update_fields=["status", "updated_at"])
            _audit(payment, "reference_conflict")
            conflict = True
        else:
            if not payment.reference:
                payment.reference = reference  # Strictly from provider's authenticated response.
            if (
                (expected_status and payment.status != expected_status)
                or order.status != "payment_pending"
                or order.total_amount != payment.amount
                or order.currency != payment.currency
            ):
                payment.status = Payment.Status.RECONCILE
                _audit(payment, "verified_order_conflict")
                conflict = True
            else:
                changed = Order.objects.filter(
                    pk=order.pk,
                    status="payment_pending",
                    total_amount=payment.amount,
                    currency=payment.currency,
                ).update(status="paid")
                if changed == 1:
                    payment.status = Payment.Status.PAID
                    _audit(payment, event)
                    conflict = False
                else:
                    payment.status = Payment.Status.RECONCILE
                    _audit(payment, "verified_order_conflict")
                    conflict = True
            payment.save(update_fields=["reference", "status", "updated_at"])
    if conflict:
        raise PaymentError("Verified payment requires reconciliation.", 409)
    _after_paid(payment_id)
    return {"status": "paid"}


def _after_paid(payment_id):
    """Run automatic delivery once the order is definitively paid.

    Deliberately isolated: a delivery problem must never make a successful
    payment look like a failure to the customer. The order is already paid by
    the time this runs, and every failure path inside raises nothing — it records
    a review state and alerts a human instead.
    """
    try:
        from shop.models import Order

        order_id = Payment.objects.values_list("order_id", flat=True).get(pk=payment_id)
        order = Order.objects.filter(pk=order_id).first()
        if order is None or order.status != "paid":
            return
        if not order.items.exists():
            _credit_wallet_for_topup(order)
            return
        from shop_suppliers.auto_delivery import deliver_paid_order

        summary = deliver_paid_order(order)
        if any(summary.values()):
            logger.info("auto-delivery for order %s: %s", order_id, summary)
    except Exception:  # noqa: BLE001 - never break the payment response
        logger.exception("auto-delivery could not run for payment %s", payment_id)


def _credit_wallet_for_topup(order):
    """Credit the wallet for a paid top-up order exactly once.

    The ledger row is unique per order, so a replayed callback or a second
    confirmation cannot credit twice. The order is already paid at this point;
    a failure here is logged and left to reconciliation, never raised.
    """
    from shop.models import OrderIdempotency
    from shop.services import topup_request_digest
    from wallet.models import WalletTransaction
    from wallet.services import adjust_balance, get_wallet

    # An empty order is only a top-up if it was created as one: an order whose
    # items were all removed by an operator must never become free wallet money.
    claim = (
        OrderIdempotency.objects.filter(order=order)
        .values_list("request_digest", flat=True)
        .first()
    )
    if claim != topup_request_digest(order.total_amount, order.currency):
        logger.warning("order %s is empty but not a top-up; not crediting", order.pk)
        return
    if WalletTransaction.objects.filter(order=order, kind=WalletTransaction.Kind.DEPOSIT).exists():
        return
    wallet = get_wallet(order.user)
    try:
        adjust_balance(
            wallet=wallet,
            amount=order.total_amount,
            kind=WalletTransaction.Kind.DEPOSIT,
            actor=None,
            note=f"wallet top-up {order.pk}",
            order=order,
        )
    except Exception:
        # A concurrent payment replay may race at this point; the unique ledger
        # constraint is the final exactly-once guard. Never fail a paid response.
        if WalletTransaction.objects.filter(
            order=order, kind=WalletTransaction.Kind.DEPOSIT
        ).exists():
            return
        raise
    logger.info("wallet %s credited for top-up order %s", wallet.pk, order.pk)

