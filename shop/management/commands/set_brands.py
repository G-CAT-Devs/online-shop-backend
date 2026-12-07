"""Fill Product.brand from the product name using the detection table.

    python manage.py set_brands --dry-run
    python manage.py set_brands            # writes what it can detect
    python manage.py set_brands --overwrite  # also replaces an existing brand

Detection is a suggestion: an operator can override any value in the admin, and
this command never overwrites unless asked, so a manual correction survives.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from shop.brands import detect_brand
from shop.models import Product


class Command(BaseCommand):
    help = "Detect and store the brand of each product from its name."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument(
            "--overwrite",
            action="store_true",
            help="Replace brands that are already set",
        )

    def handle(self, *args, **options):
        dry = options["dry_run"]
        overwrite = options["overwrite"]

        updates, skipped, unknown = [], 0, 0
        for product in Product.objects.only("id", "name", "brand"):
            if product.brand and not overwrite:
                skipped += 1
                continue
            brand = detect_brand(product.name)
            if not brand:
                unknown += 1
                continue
            if brand != product.brand:
                updates.append((product, brand))

        for product, brand in updates[:20]:
            self.stdout.write(f"  {product.name[:44]:46} -> {brand}")

        if dry:
            self.stdout.write(
                self.style.WARNING(
                    f"dry run: {len(updates)} would change, "
                    f"{skipped} already set, {unknown} unrecognised"
                )
            )
            return

        with transaction.atomic():
            for product, brand in updates:
                product.brand = brand
                product.save(update_fields=["brand", "updated_at"])

        self.stdout.write(
            self.style.SUCCESS(
                f"updated {len(updates)}; already set {skipped}; "
                f"unrecognised {unknown} (set those by hand in the admin)"
            )
        )
        if unknown:
            self.stdout.write("unrecognised products:")
            for product in Product.objects.filter(brand="").only("name")[:20]:
                self.stdout.write(f"  {product.name[:60]}")
