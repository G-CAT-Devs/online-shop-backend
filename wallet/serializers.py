from rest_framework import serializers

from .models import Wallet, WalletTransaction


class WalletSerializer(serializers.ModelSerializer):
    username = serializers.CharField(source="user.username", read_only=True)

    class Meta:
        model = Wallet
        fields = ["id", "user", "username", "balance", "currency", "updated_at"]
        read_only_fields = fields


class WalletTransactionSerializer(serializers.ModelSerializer):
    kind_display = serializers.CharField(source="get_kind_display", read_only=True)

    class Meta:
        model = WalletTransaction
        fields = [
            "id",
            "kind",
            "kind_display",
            "amount",
            "balance_after",
            "note",
            "order",
            "created_at",
        ]
        read_only_fields = fields


class WalletAdjustSerializer(serializers.Serializer):
    """Staff-only request to credit or debit a wallet."""

    amount = serializers.DecimalField(max_digits=18, decimal_places=2)
    kind = serializers.ChoiceField(choices=WalletTransaction.Kind.values)
    note = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")

    def validate_amount(self, value):
        if value == 0:
            raise serializers.ValidationError("Amount must be nonzero.")
        return value
