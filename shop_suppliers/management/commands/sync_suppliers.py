"""Fetch supplier catalogs and import them into the shop product table.

This is an operator command. It only performs read-only supplier GETs: it never
places a supplier order and never spends the reseller wallet. Run it from a
console or a scheduled worker, never from a customer request. Once an hour the
Celery beat schedule runs the same work through
``shop_suppliers.tasks.sync_supplier_catalog``.

    python manage.py sync_suppliers --provider aix
    python manage.py sync_suppliers --provider akunding --dry-run
    python manage.py sync_suppliers --provider all --no-review
    python manage.py sync_suppliers --provider all --sync   # also fetch first
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from shop_suppliers.catalog_import import import_available_products, record_run
from shop_suppliers.clients import (
    AixClient,
    AkundingClient,
    SupplierClientError,
    SupplierConfigurationError,
)
from shop_suppliers.models import Supplier
from shop_suppliers.services import sync_catalog

CLIENTS = {Supplier.AIX: AixClient, Supplier.AKUNDING: AkundingClient}


class Command(BaseCommand):
    help = "Synchronize supplier catalogs and import products (read-only at the supplier)."

    def add_arguments(self, parser):
        parser.add_argument("--provider", choices=["aix", "akunding", "all"], default="all")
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
            "--sync",
            action="store_true",
            help=(
                "Fetch the supplier catalog first (same as the scheduled sync) "
                "instead of importing the existing snapshot."
            ),
        )
        parser.add_argument(
            "--deactivate-missing",
            action="store_true",
            help="Deactivate shop products that disappeared from the supplier catalog.",
        )
        parser.add_argument(
            "--sync-stock",
            action="store_true",
            help=(
                "Mirror supplier stock into sellable stock (audited delta). "
                "Without it, stock stays a manual admin decision."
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
        providers = list(CLIENTS) if options["provider"] == "all" else [options["provider"]]
        for provider in providers:
            self._provider(
                provider,
                dry_run=options["dry_run"],
                require_review=(
                    settings.SHOP_SUPPLIERS_IMPORT_REQUIRE_REVIEW and not options["no_review"]
                ),
                allow_sqlite_dev_sync=options["allow_sqlite_dev_sync"],
                do_sync=options["sync"],
                deactivate_missing=options["deactivate_missing"],
                sync_stock=options["sync_stock"],
            )

    def _provider(
        self,
        provider,
        *,
        dry_run,
        require_review,
        allow_sqlite_dev_sync=False,
        do_sync=False,
        deactivate_missing=False,
        sync_stock=False,
    ):
        label = provider.upper()
        started_at = timezone.now()
        self.stdout.write(f"[{label}] Fetching supplier catalog...")
        try:
            if dry_run:
                # Keep the old dry-run contract: fetch and validate only.
                products = CLIENTS[provider]().list_products()
                available = [product for product in products if product["available"]]
                self.stdout.write(
                    f"[{label}] {len(available)} of {len(products)} supplier products "
                    "are available."
                )
                for product in available[:20]:
                    self.stdout.write(
                        f"  {product['external_sku']}: {product['name']} "
                        f"{product['supplier_price']} USDT, stock {product['supplier_stock']}"
                    )
                self.stdout.write(self.style.WARNING("Dry run: nothing was written."))
                return
            if do_sync:
                # Same fetch as the scheduled task, then import the snapshot.
                sync_catalog(provider, require_row_locks=not allow_sqlite_dev_sync)
            counts = import_available_products(
                provider,
                require_review=require_review,
                deactivate_missing=deactivate_missing,
                sync_stock=sync_stock,
            )
        except SupplierConfigurationError:
            raise CommandError(
                f"[{label}] API key is not configured. Set "
                f"{'AIX_API_KEY' if provider == 'aix' else 'AKUNDING_API_KEY'} in .env."
            ) from None
        except SupplierClientError as exc:
            record_run(provider, started_at=started_at, error=f"{type(exc).__name__}: {exc}")
            raise CommandError(f"[{label}] Supplier request failed: {exc}") from None
        except Exception as exc:  # ImproperlyConfigured (row locks), SyncSuperseded, ...
            record_run(provider, started_at=started_at, error=f"{type(exc).__name__}: {exc}")
            raise CommandError(f"[{label}] Catalog sync failed: {exc}") from None

        record_run(provider, started_at=started_at, counts=counts)
        mode = "inactive (review required)" if require_review else "active"
        stock_note = (
            f"{counts.get('stock_changed', 0)} stock levels updated from the supplier."
            if sync_stock
            else "Supplier stock was not applied; set shop stock in admin."
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"[{label}] Imported {counts['created']} new and {counts['updated']} "
                f"existing products ({mode}); {counts['deactivated']} deactivated. "
                f"{stock_note}"
            )
        )
