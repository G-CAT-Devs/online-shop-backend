import uuid

from django.db import models
from django.db.models import Q


class Payment(models.Model):
    """One permanent payment attempt per order; manual reconciliation, not retries."""

    class Provider(models.TextChoices):
        ZARINPAL = "zarinpal", "ZarinPal"
        PACKPAY = "packpay", "PackPay"
        NOWPAYMENTS = "nowpayments", "NOWPayments"
        TELEGRAM_STARS = "telegram_stars", "Telegram Stars"

    class Status(models.TextChoices):
        CREATING = "creating", "Creating"
        PENDING = "pending", "Pending"
        VERIFYING = "verifying", "Verification in progress"
        RECONCILE = "reconcile", "Reconciliation required"
        PAID = "paid", "Paid"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.OneToOneField("shop.Order", on_delete=models.PROTECT, related_name="payment")
    provider = models.CharField(max_length=16, choices=Provider.choices)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.CREATING)
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    currency = models.CharField(max_length=3)
    provider_payment_id = models.CharField(max_length=128, null=True, blank=True)
    reference = models.CharField(max_length=128, blank=True, default="")
    # What the customer is actually charged, which may be a different currency
    # than the order (for example Telegram Stars for a USD order). `amount` and
    # `currency` stay the authoritative order value; the settlement check
    # compares the gateway's report against `charge_amount`.
    charge_amount = models.DecimalField(max_digits=18, decimal_places=4, null=True, blank=True)
    charge_currency = models.CharField(max_length=3, blank=True, default="")
    # The rate frozen at quote time, so a later rate move cannot change the bill.
    quoted_rate = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    quoted_at = models.DateTimeField(null=True, blank=True)
    quote_expires_at = models.DateTimeField(null=True, blank=True)
    # Only values from the provider create response are stored; never callback input.
    pay_address = models.CharField(max_length=256, blank=True, default="")
    pay_extra_id = models.CharField(max_length=256, blank=True, default="")
    pay_amount = models.CharField(max_length=64, blank=True, default="")
    pay_currency = models.CharField(max_length=32, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "provider_payment_id"],
                condition=Q(provider_payment_id__isnull=False),
                name="shop_pay_provider_payment_id_uniq",
            ),
        ]


class PaymentAudit(models.Model):
    """Minimal non-secret decision trail. No payload, card data or exception text."""

    payment = models.ForeignKey(
        Payment, on_delete=models.PROTECT, related_name="audit_events", null=True, blank=True
    )
    event = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
