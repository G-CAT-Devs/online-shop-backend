"""Supplier snapshot -> shop catalog import, shared by the CLI and the schedule.

The snapshot table (``SupplierProduct``) is written by ``services.sync_catalog``;
this module mirrors it into ``shop.Product``. It never copies supplier stock into
``Product.stock_quantity`` (that stays an operator decision) and never touches
prices of products that disappeared from the supplier catalog except by
deactivating them.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from shop.models import Category, Product
from shop_suppliers.models import SupplierProduct

CATEGORY_SLUG = "ai-subscriptions"
CATEGORY_NAME = "AI subscriptions"


def slug_for(provider, sku):
    """Deterministic, URL-safe slug that stays inside the 210 character limit."""
    raw = f"{provider}-{sku}".lower()
    cleaned = "".join(char if char.isalnum() or char == "-" else "-" for char in raw)
    cleaned = "-".join(part for part in cleaned.split("-") if part)
    return cleaned[:210].rstrip("-") or "supplier-product"


def selling_price(supplier_price):
    margin = Decimal(settings.SHOP_SUPPLIERS_IMPORT_MARGIN_PERCENT) / Decimal("100")
    value = Decimal(supplier_price) * (Decimal("1") + margin)
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def import_available_products(provider, *, require_review, deactivate_missing=False):
    """Import/refresh the shop products for one provider's available snapshot.

    Returns ``{"created", "updated", "deactivated"}`` counts. A supplier entry
    that is no longer available is never deleted; its shop product is only
    deactivated when ``deactivate_missing`` is set (the scheduled sync does
    that so the storefront reflects the supplier catalog).
    """
    products = [
        {
            "external_sku": snapshot.external_sku,
            "name": snapshot.name,
            "description": snapshot.description,
            "supplier_price": snapshot.supplier_price,
        }
        for snapshot in SupplierProduct.objects.filter(provider=provider, available=True).order_by(
            "external_sku"
        )
    ]
    counts = {"created": 0, "updated": 0, "deactivated": 0}
    seen_slugs = set()
    with transaction.atomic():
        category, _ = Category.objects.get_or_create(
            slug=CATEGORY_SLUG, defaults={"name": CATEGORY_NAME}
        )
        for snapshot in products:
            slug = slug_for(provider, snapshot["external_sku"])
            seen_slugs.add(slug)
            defaults = {
                "category": category,
                "name": snapshot["name"][:200],
                "description": snapshot.get("description", "")[:5000],
                "kind": Product.Kind.SUBSCRIPTION,
                "price": selling_price(snapshot["supplier_price"]),
                "currency": "USD",
                "provider": provider,
                "external_sku": snapshot["external_sku"][:200],
                "is_active": False if require_review else True,
            }
            _product, is_new = Product.objects.update_or_create(slug=slug, defaults=defaults)
            counts["created" if is_new else "updated"] += 1
        if deactivate_missing:
            counts["deactivated"] = (
                Product.objects.filter(provider=provider, is_active=True)
                .exclude(slug__in=seen_slugs)
                .update(is_active=False)
            )
    return counts


def record_run(provider, *, started_at, counts=None, error=""):
    """Persist the outcome of one scheduled import for operator visibility."""
    from shop_suppliers.models import CatalogSyncRun

    CatalogSyncRun.objects.update_or_create(
        provider=provider,
        defaults={
            "last_started_at": started_at,
            **(
                {
                    "last_error": error[:300],
                    "created_count": 0,
                    "updated_count": 0,
                    "deactivated_count": 0,
                }
                if error
                else {
                    "last_error": "",
                    "last_success_at": timezone.now(),
                    "created_count": counts["created"],
                    "updated_count": counts["updated"],
                    "deactivated_count": counts["deactivated"],
                }
            ),
        },
    )
