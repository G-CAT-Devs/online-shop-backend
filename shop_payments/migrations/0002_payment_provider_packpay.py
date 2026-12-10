from django.db import migrations, models


class Migration(migrations.Migration):
    """Register the PackPay provider choice.

    Choices are not a database constraint, so this migration changes no schema;
    it exists so ``makemigrations --check`` stays green.
    """

    dependencies = [
        ("shop_payments", "0001_initial"),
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
                ],
                max_length=16,
            ),
        ),
    ]
