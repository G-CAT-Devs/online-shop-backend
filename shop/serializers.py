from decimal import Decimal

from rest_framework import serializers

from .models import Category, Order, OrderItem, Product


class StrictSerializer(serializers.Serializer):
    """Reject unknown/untrusted fields rather than silently discarding them."""

    def to_internal_value(self, data):
        if isinstance(data, dict):
            unknown = set(data) - set(self.fields)
            if unknown:
                # Do not reflect arbitrary input field names into error responses:
                # clients may accidentally submit credentials in a field name.
                raise serializers.ValidationError(
                    {"non_field_errors": ["Unexpected field in request."]}
                )
        return super().to_internal_value(data)


class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ["id", "name", "slug", "description"]
        read_only_fields = fields


class ProductSerializer(serializers.ModelSerializer):
    class Meta:
        model = Product
        fields = [
            "id",
            "category",
            "name",
            "slug",
            "description",
            "description_fa",
            "brand",
            "product_type",
            "kind",
            "price",
            "currency",
            "stock_quantity",
        ]
        read_only_fields = fields


class OrderItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = OrderItem
        fields = ["id", "product", "product_name", "quantity", "unit_price", "total_price"]
        read_only_fields = fields


class OrderSerializer(serializers.ModelSerializer):
    items = OrderItemSerializer(many=True, read_only=True)

    class Meta:
        model = Order
        fields = ["id", "status", "total_amount", "currency", "items", "created_at", "updated_at"]
        read_only_fields = fields


class StrictIntegerField(serializers.IntegerField):
    def to_internal_value(self, data):
        # DRF accepts JSON floats such as 1.0; require an actual integer or a
        # canonical integer string, not an accidental decimal or boolean.
        if isinstance(data, bool) or not (
            isinstance(data, int) or (isinstance(data, str) and data.isascii() and data.isdigit())
        ):
            raise serializers.ValidationError("Quantity must be a positive integer.")
        return super().to_internal_value(data)


class OrderItemCreateSerializer(StrictSerializer):
    product = serializers.UUIDField()
    quantity = StrictIntegerField(min_value=1, max_value=2147483647)


class OrderCreateSerializer(StrictSerializer):
    items = OrderItemCreateSerializer(many=True, allow_empty=False, max_length=100)

    def validate_items(self, items):
        products = [item["product"] for item in items]
        if len(set(products)) != len(products):
            raise serializers.ValidationError("Each product may only appear once.")
        return items


class TopupCreateSerializer(StrictSerializer):
    """A wallet top-up: the customer names the amount, the server never guesses."""

    amount = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("1"))
    currency = serializers.ChoiceField(choices=["USD", "IRT"], default="USD")

    def validate_amount(self, amount):
        if amount != amount.quantize(Decimal("0.01")):
            raise serializers.ValidationError("At most two decimal places.")
        return amount
