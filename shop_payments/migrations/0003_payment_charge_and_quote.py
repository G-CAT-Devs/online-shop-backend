from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("shop_payments", "0002_payment_provider_packpay"),
    ]

    operations = [
        migrations.AddField(
            model_name="payment",
            name="charge_amount",
            field=models.DecimalField(
                blank=True, decimal_places=4, max_digits=18, null=True
            ),
        ),
        migrations.AddField(
            model_name="payment",
            name="charge_currency",
            field=models.CharField(blank=True, default="", max_length=3),
        ),
        migrations.AddField(
            model_name="payment",
            name="quoted_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="payment",
            name="quoted_rate",
            field=models.DecimalField(
                blank=True, decimal_places=6, max_digits=18, null=True
            ),
        ),
        migrations.AddField(
            model_name="payment",
            name="quote_expires_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
