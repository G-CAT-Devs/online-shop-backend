"""Atomic wallet operations. Callers must enforce staff/owner permissions."""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F

from .models import Wallet, WalletTransaction


class WalletError(ValidationError):
    """A wallet change was rejected; the message is safe to show to the user."""


def get_wallet(user):
    wallet, _ = Wallet.objects.get_or_create(user=user)
    return wallet


def adjust_balance(*, wallet, amount, kind, actor, note="", order=None):
    """Change a balance exactly once and record it in the ledger.

    Negative amounts withdraw. A withdrawal can never take the balance below
    zero: the conditional UPDATE is the guard, even under concurrency.
    """
    amount = Decimal(amount)
    if not amount.is_finite() or amount == 0:
        raise WalletError("Amount must be a nonzero number.")
    if amount != amount.quantize(Decimal("0.01")):
        raise WalletError("Amount must have at most two decimal places.")
    if kind not in WalletTransaction.Kind.values:
        raise WalletError("Unknown transaction kind.")
    with transaction.atomic():
        query = Wallet.objects.filter(pk=wallet.pk)
        if amount < 0:
            query = query.filter(balance__gte=-amount)
        updated = query.update(balance=F("balance") + amount)
        if updated != 1:
            raise WalletError("Insufficient wallet balance.")
        current = Wallet.objects.select_for_update().get(pk=wallet.pk)
        if current.balance < 0 or current.balance > Decimal("99999999999999.99"):
            raise WalletError("Wallet balance limit exceeded.")
        return WalletTransaction.objects.create(
            wallet=current,
            kind=kind,
            amount=amount,
            balance_after=current.balance,
            note=note[:300],
            actor=actor,
            order=order,
        )
