"""Fetch supplier catalogs and import them into the shop product table.

This is an operator command. It only performs read-only supplier GETs: it never
places a supplier order and never spends the reseller wallet. Run it from a
console or a scheduled worker, never from a customer request.

    python manage.py sync_suppliers --provider aix
    python manage.py sync_suppliers --provider akunding --dry-run
    python manage.py sync_suppliers --provider all --no-review
"""

from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from shop.models import Category, Product
from shop_suppliers.clients import (
    AixClient,
    AkundingClient,
    SupplierClientError,
    SupplierConfigurationError,
)
from shop_suppliers.models import Supplier, SupplierProduct
from shop_suppliers.services import sync_catalog

CLIENTS = {Supplier.AIX: AixClient, Supplier.AKUNDING: AkundingClient}
CATEGORY_SLUG = "ai-subscriptions"
CATEGORY_NAME = "AI subscriptions"


def _slug(provider, sku):
    """Deterministic, URL-safe slug that stays inside the 210 character limit."""
    raw = f"{provider}-{sku}".lower()
    cleaned = "".join(char if char.isalnum() or char == "-" else "-" for char in raw)
    cleaned = "-".join(part for part in cleaned.split("-") if part)
    return cleaned[:210].rstrip("-") or "supplier-product"


def _price(supplier_price):
    margin = Decimal(settings.SHOP_SUPPLIERS_IMPORT_MARGIN_PERCENT) / Decimal("100")
    value = Decimal(supplier_price) * (Decimal("1") + margin)
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class Command(BaseCommand):
    help = "Synchronize supplier catalogs and import products (read-only at the supplier)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--provider", choices=["aix", "akunding", "all"], default="all"
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Fetch and validate but do not write anything to the database.",
        )
        parser.add_argument(
            "--no-review",
            action="store_true",
            help=(
                "Activate imported products immediately. Only use after reviewing "
                "prices; the default keeps them inactive for manual review."
            ),
        )

        parser.add_argument(
            "--allow-sqlite-dev-sync",
            action="store_true",
            help=(
                "Allow the snapshot sync on SQLite for single-process local development. "
                "Without row locks concurrent runs can race; never use in production."
            ),
        )

    def handle(self, *args, **options):
        providers = (
            list(CLIENTS) if options["provider"] == "all" else [options["provider"]]
        )
        for provider in providers:
            self._provider(
                provider,
                dry_run=options["dry_run"],
                require_review=(
                    settings.SHOP_SUPPLIERS_IMPORT_REQUIRE_REVIEW and not options["no_review"]
                ),
                allow_sqlite_dev_sync=options["allow_sqlite_dev_sync"],
            )

    def _provider(self, provider, *, dry_run, require_review, allow_sqlite_dev_sync=False):
        label = provider.upper()
        self.stdout.write(f"[{label}] Fetching supplier catalog...")
        try:
            if dry_run:
                products = CLIENTS[provider]().list_products()
            else:
                sync_catalog(provider, require_row_locks=not allow_sqlite_dev_sync)
                products = [
                    {
                        "external_sku": snapshot.external_sku,
                        "name": snapshot.name,
                        "description": snapshot.description,
                        "supplier_price": snapshot.supplier_price,
                        "supplier_stock": snapshot.supplier_stock,
                        "available": snapshot.available,
                    }
                    for snapshot in SupplierProduct.objects.filter(
                        provider=provider, available=True
                    ).order_by("external_sku")
                ]
        except SupplierConfigurationError:
            raise CommandError(
                f"[{label}] API key is not configured. Set "
                f"{'AIX_API_KEY' if provider == 'aix' else 'AKUNDING_API_KEY'} in .env."
            ) from None
        except SupplierClientError as exc:
            raise CommandError(f"[{label}] Supplier request failed: {exc}") from None
        except Exception as exc:  # ImproperlyConfigured (row locks), SyncSuperseded, ...
            raise CommandError(f"[{label}] Catalog sync failed: {exc}") from None

        self.stdout.write(f"[{label}] {len(products)} available products fetched.")
        if dry_run:
            for product in products[:20]:
                self.stdout.write(
                    f"  {product['external_sku']}: {product['name']} "
                    f"{product['supplier_price']} USDT, stock {product['supplier_stock']}"
                )
            self.stdout.write(self.style.WARNING("Dry run: nothing was written."))
            return

        created = updated = 0
        with transaction.atomic():
            category, _ = Category.objects.get_or_create(
                slug=CATEGORY_SLUG, defaults={"name": CATEGORY_NAME}
            )
            for snapshot in products:
                defaults = {
                    "category": category,
                    "name": snapshot["name"][:200],
                    "description": snapshot.get("description", "")[:5000],
                    "kind": Product.Kind.SUBSCRIPTION,
                    "price": _price(snapshot["supplier_price"]),
                    "currency": "USD",
                    "provider": provider,
                    "external_sku": snapshot["external_sku"][:200],
                    "is_active": False if require_review else True,
                }
                product, is_new = Product.objects.update_or_create(
                    slug=_slug(provider, snapshot["external_sku"]),
                    defaults=defaults,
                )
                if is_new:
                    created += 1
                else:
                    updated += 1
        mode = "inactive (review required)" if require_review else "active"
        self.stdout.write(
            self.style.SUCCESS(
                f"[{label}] Imported {created} new and {updated} existing products "
                f"({mode}). Supplier stock is advisory; set shop stock in admin."
            )
        )
