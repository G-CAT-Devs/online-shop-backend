# Initial isolated supplier tables. No data migration or supplier calls.
import django.db.models.deletion
import uuid

from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = [("shop", "0001_initial")]

    operations = [
        migrations.CreateModel(
            name="CatalogSyncLock",
            fields=[
                (
                    "provider",
                    models.CharField(
                        choices=[("aix", "AIX"), ("akunding", "Akunding")],
                        max_length=16,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("generation", models.PositiveBigIntegerField(default=0, editable=False)),
                ("last_successful_generation", models.PositiveBigIntegerField(default=0, editable=False)),
            ],
        ),
        migrations.CreateModel(
            name="Fulfillment",
            fields=[
                (
                    "id",
                    models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False),
                ),
                ("request_id", models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                (
                    "status",
                    models.CharField(
                        choices=[("created", "Created"), ("delivered", "Delivered")],
                        default="created",
                        max_length=16,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "order_item",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="supplier_fulfillment",
                        to="shop.orderitem",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="EncryptedDelivery",
            fields=[
                (
                    "fulfillment",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        primary_key=True,
                        related_name="encrypted_delivery",
                        serialize=False,
                        to="shop_suppliers.fulfillment",
                    ),
                ),
                ("ciphertext", models.BinaryField(editable=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
        ),
        migrations.CreateModel(
            name="SupplierProduct",
            fields=[
                (
                    "id",
                    models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False),
                ),
                ("provider", models.CharField(choices=[("aix", "AIX"), ("akunding", "Akunding")], max_length=16)),
                ("external_sku", models.CharField(max_length=255)),
                ("name", models.CharField(max_length=255)),
                ("supplier_price", models.DecimalField(decimal_places=8, max_digits=20)),
                ("currency", models.CharField(default="USDT", editable=False, max_length=4)),
                ("supplier_stock", models.PositiveIntegerField()),
                ("available", models.BooleanField(default=False)),
                ("last_seen_sync", models.UUIDField(editable=False)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(fields=("provider", "external_sku"), name="supplier_product_key")
                ]
            },
        ),
    ]
