# Payment data intentionally lives in its own app.
import uuid

import django.db.models.deletion
from django.db import migrations, models
from django.db.models import Q


class Migration(migrations.Migration):
    initial = True

    dependencies = [("shop", "0001_initial")]

    operations = [
        migrations.CreateModel(
            name="Payment",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("provider", models.CharField(choices=[("zarinpal", "ZarinPal"), ("nowpayments", "NOWPayments")], max_length=16)),
                ("status", models.CharField(choices=[("creating", "Creating"), ("pending", "Pending"), ("verifying", "Verification in progress"), ("reconcile", "Reconciliation required"), ("paid", "Paid")], default="creating", max_length=16)),
                ("amount", models.DecimalField(decimal_places=2, max_digits=18)),
                ("currency", models.CharField(max_length=3)),
                ("provider_payment_id", models.CharField(blank=True, max_length=128, null=True)),
                ("reference", models.CharField(blank=True, default="", max_length=128)),
                ("pay_address", models.CharField(blank=True, default="", max_length=256)),
                ("pay_extra_id", models.CharField(blank=True, default="", max_length=256)),
                ("pay_amount", models.CharField(blank=True, default="", max_length=64)),
                ("pay_currency", models.CharField(blank=True, default="", max_length=32)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("order", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="payment", to="shop.order")),
            ],
            options={
                "constraints": [models.UniqueConstraint(condition=Q(provider_payment_id__isnull=False), fields=("provider", "provider_payment_id"), name="shop_pay_provider_payment_id_uniq")],
            },
        ),
        migrations.CreateModel(
            name="PaymentAudit",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("event", models.CharField(max_length=64)),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("payment", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="audit_events", to="shop_payments.payment")),
            ],
        ),
    ]
