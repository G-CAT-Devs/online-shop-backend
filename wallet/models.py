"""Customer wallet: one balance per user plus an immutable ledger.

Money is stored in the same units as shop orders (IRT = whole toman,
USD = cents). Only staff can change a balance, and every change writes a
ledger row in the same transaction. Users may only read their own wallet.
"""

import uuid

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models

MAX_BALANCE = 999_999_999_999_99  # 14 digits of whole units, cents


class Wallet(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="wallet"
    )
    balance = models.DecimalField(
        max_digits=18, decimal_places=2, default=0, validators=[MinValueValidator(0)]
    )
    currency = models.CharField(
        max_length=3, choices=[("IRT", "Iranian toman"), ("USD", "US dollar")], default="IRT"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                name="wallet_non_negative", condition=models.Q(balance__gte=0)
            ),
        ]

    def __str__(self):
        return f"{self.user_id}: {self.balance} {self.currency}"


class WalletTransaction(models.Model):
    """Append-only ledger. Never edited or deleted through the API."""

    class Kind(models.TextChoices):
        DEPOSIT = "deposit", "Deposit"
        WITHDRAWAL = "withdrawal", "Withdrawal"
        ADJUSTMENT = "adjustment", "Adjustment"
        PURCHASE = "purchase", "Purchase"
        REFUND = "refund", "Refund"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    wallet = models.ForeignKey(Wallet, on_delete=models.PROTECT, related_name="transactions")
    kind = models.CharField(max_length=16, choices=Kind.choices)
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    balance_after = models.DecimalField(max_digits=18, decimal_places=2)
    note = models.CharField(max_length=300, blank=True)
    order = models.ForeignKey(
        "shop.Order", on_delete=models.PROTECT, null=True, blank=True, related_name="wallet_transactions"
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="wallet_transactions_made",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                name="wallet_tx_nonzero", condition=~models.Q(amount=0)
            ),
            # A paid order may credit a wallet at most once, whatever the gateway
            # does with callbacks: the database is the final exactly-once guard.
            models.UniqueConstraint(
                fields=["order", "kind"],
                condition=models.Q(order__isnull=False, kind="deposit"),
                name="wallet_one_deposit_per_order",
            ),
        ]

    def __str__(self):
        return f"{self.wallet_id}: {self.amount:+} ({self.kind})"
