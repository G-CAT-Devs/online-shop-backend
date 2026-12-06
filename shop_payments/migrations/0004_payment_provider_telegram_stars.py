from django.db import migrations, models


class Migration(migrations.Migration):
    """Register the Telegram Stars provider choice (no schema change)."""

    dependencies = [
        ("shop_payments", "0003_payment_charge_and_quote"),
    ]

    operations = [
        migrations.AlterField(
            model_name="payment",
            name="provider",
            field=models.CharField(
                choices=[
                    ("zarinpal", "ZarinPal"),
                    ("packpay", "PackPay"),
                    ("nowpayments", "NOWPayments"),
                    ("telegram_stars", "Telegram Stars"),
                ],
                max_length=16,
            ),
        ),
    ]
