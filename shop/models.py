from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Floor, Round

from common.models import BaseModel

# SQLite stores DecimalField values as floating point. This limit keeps two-place
# amounts within Django's 15-significant-digit SQLite conversion on reads.
MAX_AMOUNT = Decimal("999999999999.99")
MAX_STOCK = 9223372036854775807


class Currency(models.TextChoices):
    IRT = "IRT", "Iranian toman"
    USD = "USD", "US dollar"


def validate_amount(amount, currency, field):
    """Validate money as decimal units, not rials or binary floats."""
    if amount is None or currency not in Currency.values:
        return
    try:
        amount = Decimal(amount)
        valid = amount.is_finite() and Decimal("0") <= amount <= MAX_AMOUNT
        if valid:
            valid = amount == amount.quantize(Decimal("0.01"))
        if valid and currency == Currency.IRT:
            valid = amount == amount.to_integral_value()
    except (ValueError, TypeError, ArithmeticError):
        valid = False
    if not valid:
        raise ValidationError(
            {
                field: "Amount must be non-negative, within the limit, and use IRT whole toman or USD cents."
            }
        )


def amount_constraint(field, currency_field, name):
    return models.CheckConstraint(
        name=name,
        condition=(
            Q(**{f"{field}__gte": 0, f"{field}__lte": MAX_AMOUNT})
            & Q(**{field: Round(F(field), 2)})
            & (
                Q(**{currency_field: Currency.USD})
                | (Q(**{currency_field: Currency.IRT}) & Q(**{field: Floor(F(field))}))
            )
        ),
    )


class Category(BaseModel):
    name = models.CharField(max_length=150)
    slug = models.SlugField(max_length=160, unique=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta(BaseModel.Meta):
        verbose_name_plural = "categories"

    def __str__(self):
        return self.name


class ShopSetting(models.Model):
    """Runtime-editable shop configuration, changed by staff in the Django admin.

    The enrichment API key is stored as plain text **because the operator asked
    for exactly that**: it is a service credential for our own gateway, it is
    never returned by a public API, and it is masked in the admin list. Never put
    a customer secret here.
    """

    class Key(models.TextChoices):
        ENRICH_BASE_URL = "enrich_base_url", "Enrichment base URL"
        ENRICH_MODEL = "enrich_model", "Enrichment model"
        ENRICH_API_KEY = "enrich_api_key", "Enrichment API key"
        DISPLAY_MARKUP_PERCENT = "display_markup_percent", "Display price markup percent"

    key = models.CharField(max_length=64, choices=Key.choices, unique=True)
    value = models.TextField(blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["key"]
        verbose_name = "shop setting"
        verbose_name_plural = "shop settings"

    def __str__(self):
        # Never render the key's value in a repr, a list or a log line.
        if self.key == self.Key.ENRICH_API_KEY:
            return f"{self.get_key_display()}: {'set' if self.value else 'not set'}"
        return f"{self.get_key_display()}: {self.value}"

    @classmethod
    def get(cls, key, default=""):
        value = cls.objects.filter(key=key).values_list("value", flat=True).first()
        return default if value in (None, "") else value

    @classmethod
    def put(cls, key, value):
        setting, _ = cls.objects.update_or_create(key=key, defaults={"value": value or ""})
        return setting


class LearnedBrand(models.Model):
    """A brand name the LLM created, reused so it is never paid for twice."""

    name = models.CharField(max_length=60, unique=True)
    product_type = models.CharField(max_length=80, blank=True, default="")
    confidence = models.FloatField(default=0.0)
    sample_product = models.CharField(max_length=200, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "learned brand"
        verbose_name_plural = "learned brands"

    def __str__(self):
        return self.name


class Product(BaseModel):
    class Kind(models.TextChoices):
        SUBSCRIPTION = "subscription", "Subscription"
        LICENSE = "license", "License"

    class Provider(models.TextChoices):
        INTERNAL = "internal", "Internal"
        AIX = "aix", "AIX"
        AKUNDING = "akunding", "Akunding"

    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="products")
    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=210, unique=True)
    description = models.TextField(blank=True)
    # Persian translation of ``description``, filled by enrich_catalog
    # --translate. Kept separate so the hourly supplier sync cannot overwrite
    # it with the English source text.
    description_fa = models.TextField(blank=True, default="")
    # What the customer shops by ("ChatGPT", "CapCut"). Detected from the
    # supplier name on import and editable by an operator; empty means unknown,
    # which the storefront shows as "other" rather than guessing.
    brand = models.CharField(max_length=60, blank=True, default="", db_index=True)
    # The form of what is sold ("subscription", "redeem link", "CDK"), filled by
    # the keyword table or the LLM fallback; empty means not classified yet.
    product_type = models.CharField(max_length=80, blank=True, default="", db_index=True)
    kind = models.CharField(max_length=16, choices=Kind.choices)
    price = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(MAX_AMOUNT)],
    )
    currency = models.CharField(max_length=3, choices=Currency.choices)
    stock_quantity = models.BigIntegerField(default=0, editable=False)
    # All non-cancelled sales/reservations, including completed sales. Keeping
    # their capacity reserved means a pending cancellation can always fit even
    # after a staff restock. This is not a supplier inventory observation.
    committed_quantity = models.BigIntegerField(default=0, editable=False)
    is_active = models.BooleanField(default=True, db_index=True)
    provider = models.CharField(max_length=16, choices=Provider.choices, default=Provider.INTERNAL)
    external_sku = models.CharField(max_length=200, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            amount_constraint("price", "currency", "shop_product_valid_price"),
            models.CheckConstraint(
                name="shop_product_stock_capacity",
                condition=(
                    Q(stock_quantity__gte=0, committed_quantity__gte=0)
                    & Q(stock_quantity__lte=MAX_STOCK - F("committed_quantity"))
                ),
            ),
            models.CheckConstraint(
                name="shop_product_valid_kind",
                condition=Q(kind__in=["subscription", "license"]),
            ),
            models.CheckConstraint(
                name="shop_product_valid_provider",
                condition=Q(provider__in=["internal", "aix", "akunding"]),
            ),
        ]

    def clean(self):
        super().clean()
        validate_amount(self.price, self.currency, "price")

    def __str__(self):
        return self.name


class Order(BaseModel):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        PAYMENT_PENDING = "payment_pending", "Payment pending"
        PAID = "paid", "Paid"
        FULFILLED = "fulfilled", "Fulfilled"
        CANCELLED = "cancelled", "Cancelled"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="shop_orders"
    )
    status = models.CharField(
        max_length=24, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    total_amount = models.DecimalField(max_digits=18, decimal_places=2)
    currency = models.CharField(max_length=3, choices=Currency.choices)

    class Meta(BaseModel.Meta):
        constraints = [
            amount_constraint("total_amount", "currency", "shop_order_valid_total"),
            models.CheckConstraint(
                name="shop_order_valid_status",
                condition=Q(
                    status__in=["pending", "payment_pending", "paid", "fulfilled", "cancelled"]
                ),
            ),
        ]
        indexes = [models.Index(fields=["user", "-created_at"], name="shop_order_user_created_idx")]

    def clean(self):
        super().clean()
        validate_amount(self.total_amount, self.currency, "total_amount")

    def __str__(self):
        return str(self.pk)


class OrderItem(BaseModel):
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="items")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="order_items")
    product_name = models.CharField(max_length=200)
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    unit_price = models.DecimalField(max_digits=18, decimal_places=2)
    total_price = models.DecimalField(max_digits=18, decimal_places=2)
    # The catalog mapping may be edited later; fulfillment must use this snapshot.
    provider = models.CharField(max_length=16, choices=Product.Provider.choices)
    external_sku = models.CharField(max_length=200, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["order", "product"], name="shop_item_order_product_uniq"
            ),
            models.CheckConstraint(name="shop_item_positive_qty", condition=Q(quantity__gt=0)),
            models.CheckConstraint(
                name="shop_item_valid_amounts",
                condition=(
                    Q(unit_price__gte=0, unit_price__lte=MAX_AMOUNT)
                    & Q(total_price__gte=0, total_price__lte=MAX_AMOUNT)
                    & Q(unit_price=Round(F("unit_price"), 2))
                    & Q(total_price=Round(F("total_price"), 2))
                ),
            ),
            models.CheckConstraint(
                name="shop_item_valid_provider",
                condition=Q(provider__in=["internal", "aix", "akunding"]),
            ),
        ]

    def __str__(self):
        return f"{self.product_name} × {self.quantity}"


class OrderIdempotency(BaseModel):
    # Store only a one-way digest of the opaque client-provided key, not the key.
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    key_digest = models.CharField(max_length=64)
    request_digest = models.CharField(max_length=64)
    order = models.OneToOneField(
        Order, on_delete=models.PROTECT, null=True, related_name="idempotency"
    )

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["user", "key_digest"], name="shop_idempotency_user_key_uniq"
            )
        ]


class InventoryMovement(BaseModel):
    class Kind(models.TextChoices):
        RESERVATION = "reservation", "Order reservation"
        CANCELLATION = "cancellation", "Order cancellation"
        ADJUSTMENT = "adjustment", "Staff adjustment"

    product = models.ForeignKey(
        Product, on_delete=models.PROTECT, related_name="inventory_movements"
    )
    delta = models.BigIntegerField()
    kind = models.CharField(max_length=16, choices=Kind.choices)
    order = models.ForeignKey(
        Order, on_delete=models.PROTECT, related_name="inventory_movements", null=True, blank=True
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True
    )
    note = models.CharField(max_length=300, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.CheckConstraint(name="shop_movement_nonzero", condition=~Q(delta=0)),
            models.CheckConstraint(
                name="shop_movement_valid_kind",
                condition=Q(kind__in=["reservation", "cancellation", "adjustment"]),
            ),
        ]

    def __str__(self):
        return f"{self.product_id}: {self.delta:+d}"
