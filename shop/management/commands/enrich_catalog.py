"""Fill Product.brand and Product.product_type, with the LLM as a fallback.

    python manage.py enrich_catalog --dry-run          # show what would change
    python manage.py enrich_catalog                    # deterministic pass only
    python manage.py enrich_catalog --llm              # + the LLM for the rest
    python manage.py enrich_catalog --llm --limit 20   # bounded, for a first look
    python manage.py enrich_catalog --llm --translate   # also fill description_fa

Order of work per product:

1. ``detect_brand`` — free, deterministic, never wrong in a new way. If it knows
   the brand, the LLM is not called.
2. A brand the LLM invented earlier (``LearnedBrand``) is reused, so the same
   name is never paid for twice and an operator can see what was added.
3. Only then the LLM (``shop.enrich``), configured in the Django admin.
4. With ``--translate`` the LLM writes the Persian text into
   ``Product.description_fa``. The English ``description`` is never rewritten,
   so the hourly supplier sync stays compatible and the source stays auditable.

Nothing here touches price, stock or activation: it only fills text fields.
"""

from django.core.management.base import BaseCommand
from django.db.models import Q

from shop.brands import detect_brand
from shop.enrich import EnrichmentError, classify, translate_description
from shop.models import LearnedBrand, Product


class Command(BaseCommand):
    help = "Detect product brand/type and fill description_fa (LLM as a fallback)."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Show changes only")
        parser.add_argument(
            "--llm",
            action="store_true",
            help="Ask the configured LLM for products the keyword table cannot place",
        )
        parser.add_argument(
            "--translate",
            action="store_true",
            help="Also fill Product.description_fa with a Persian translation",
        )
        parser.add_argument(
            "--limit", type=int, default=0, help="Process at most N products (0 = all)"
        )
        parser.add_argument(
            "--overwrite", action="store_true", help="Replace values that are already set"
        )

    def handle(self, *args, **options):
        dry = options["dry_run"]
        use_llm = options["llm"]
        overwrite = options["overwrite"]

        products = Product.objects.only(
            "id", "name", "description", "description_fa", "brand", "product_type"
        ).order_by("name")
        if not overwrite:
            needs_classify = Q(brand="") | Q(product_type="")
            if options["translate"]:
                products = products.filter(
                    needs_classify | (Q(description_fa="") & ~Q(description=""))
                )
            else:
                products = products.filter(needs_classify)
        if options["limit"]:
            products = products[: options["limit"]]

        changed = detected = learned = failed = 0
        for product in products:
            brand = "" if overwrite else product.brand
            product_type = "" if overwrite else product.product_type
            description_fa = ""

            if not brand:
                brand = detect_brand(product.name)
                if brand:
                    detected += 1

            if (not brand or not product_type) and use_llm:
                answer = self._answer(product, allow_llm=not brand)
                if answer:
                    if not brand:
                        brand = answer["brand"]
                        learned += 1
                    product_type = product_type or answer["product_type"]
                elif not brand:
                    failed += 1

            if options["translate"]:
                description_fa = self._translate(product)

            fields = []
            if brand and brand != product.brand:
                fields.append("brand")
            if product_type and product_type != product.product_type:
                fields.append("product_type")
            if description_fa and description_fa != product.description_fa:
                fields.append("description_fa")
            if not fields:
                continue

            changed += 1
            self.stdout.write(
                f"  {product.name[:44]:46} -> {brand or product.brand or '-'} "
                f"/ {product_type or product.product_type or '-'}"
                + (" [fa]" if description_fa else "")
            )
            if dry:
                continue
            product.brand = brand or product.brand
            product.product_type = product_type or product.product_type
            if description_fa:
                product.description_fa = description_fa
            product.save(update_fields=[*fields, "updated_at"])

        self.stdout.write(
            self.style.SUCCESS(
                f"{'dry run: ' if dry else ''}{changed} changed "
                f"({detected} from the table, {learned} from the LLM, "
                f"{failed} unclassified)"
            )
        )

    # --- helpers -------------------------------------------------------------
    def _answer(self, product, *, allow_llm: bool) -> dict | None:
        """A learned answer first, then the LLM; None when neither works."""
        if not allow_llm:
            learned = LearnedBrand.objects.filter(
                product_type__gt="", name__iexact=product.brand
            ).first()
            return {"brand": product.brand, "product_type": learned.product_type} if learned else None
        try:
            answer = classify(product.name, product.description)
        except EnrichmentError as error:
            self.stderr.write(self.style.WARNING(f"  LLM failed for {product.name[:40]}: {error}"))
            return None
        if not answer["brand"]:
            return None
        LearnedBrand.objects.update_or_create(
            name=answer["brand"],
            defaults={
                "product_type": answer["product_type"],
                "confidence": answer["confidence"],
                "sample_product": product.name[:200],
            },
        )
        return answer

    def _translate(self, product) -> str:
        """Persian ``description_fa``, or "" when the LLM cannot produce one."""
        try:
            return translate_description(product.name, product.description or "")
        except EnrichmentError as error:
            self.stderr.write(
                self.style.WARNING(f"  translation failed for {product.name[:40]}: {error}")
            )
            return ""
