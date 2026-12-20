"""Supplier snapshot -> shop catalog import, shared by the CLI and the schedule.

The snapshot table (``SupplierProduct``) is written by ``services.sync_catalog``;
this module mirrors it into ``shop.Product``. With ``sync_stock`` the supplier's
stock becomes the sellable stock through the audited ``shop.services`` entry
point (a locked delta, so a concurrent sale is never overwritten); otherwise
stock stays an operator decision. Prices of products that disappeared from the
supplier catalog are never touched, only deactivation applies.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from shop.models import Category, Product
from shop.services import set_available_stock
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


def import_available_products(
    provider, *, require_review, deactivate_missing=False, sync_stock=False
):
    """Import/refresh the shop products for one provider's available snapshot.

    Zero-stock policy — unconditional, independent of ``deactivate_missing``
    (an active product with no supplier stock cannot be sold anyway):

    * a snapshot row with ``supplier_stock <= 0`` never creates a ``Product``;
    * an existing ``Product`` for such a row is hidden (``is_active=False``) and
      counted in ``deactivated``; nothing is deleted (``OrderItem.product`` and
      ``InventoryMovement.product`` are ``on_delete=PROTECT`` and hiding is
      reversible);
    * when the supplier stock returns above zero the product is created if it
      was missing and re-activated (``is_active=True`` unless
      ``require_review=True``, which stays inactive until reviewed).

    Returns ``{"created", "updated", "deactivated", "stock_changed"}`` counts.
    A supplier entry that is no longer available is never deleted; its shop
    product is only deactivated when ``deactivate_missing`` is set (the
    scheduled sync does that so the storefront reflects the supplier catalog).
    ``sync_stock`` copies the supplier stock onto existing products as an
    audited delta (new products get their stock on the next run). Hidden
    zero-stock products are skipped by the stock mirror: they cannot be sold,
    and their sellable stock is re-synchronized when they come back.
    """
    products = [
        {
            "external_sku": snapshot.external_sku,
            "name": snapshot.name,
            "description": snapshot.description,
            "supplier_price": snapshot.supplier_price,
            "supplier_stock": snapshot.supplier_stock,
        }
        for snapshot in SupplierProduct.objects.filter(provider=provider, available=True).order_by(
            "external_sku"
        )
    ]
    counts = {"created": 0, "updated": 0, "deactivated": 0, "stock_changed": 0}
    seen_slugs = set()
    with transaction.atomic():
        category, _ = Category.objects.get_or_create(
            slug=CATEGORY_SLUG, defaults={"name": CATEGORY_NAME}
        )
        for snapshot in products:
            slug = slug_for(provider, snapshot["external_sku"])
            seen_slugs.add(slug)
            if snapshot["supplier_stock"] <= 0:
                # No stock at the supplier: never create the product, and hide
                # an existing one. Only the active -> inactive transition is
                # counted, so repeated runs do not inflate the report.
                counts["deactivated"] += Product.objects.filter(
                    provider=provider, slug=slug, is_active=True
                ).update(is_active=False)
                continue
            defaults = {
                "category": category,
                "name": snapshot["name"][:200],
                "description": snapshot.get("description", "")[:5000],
                "kind": Product.Kind.SUBSCRIPTION,
                "price": selling_price(snapshot["supplier_price"]),
                "currency": "USD",
                "provider": provider,
                "external_sku": snapshot["external_sku"][:200],
                # Stock came back: the product is sellable again, unless it is
                # still waiting for review.
                "is_active": False if require_review else True,
            }
            previous_description = (
                Product.objects.filter(slug=slug)
                .values_list("description", flat=True)
                .first()
            )
            if previous_description is not None and previous_description != defaults["description"]:
                # The source text changed: the stored Persian translation is
                # stale until enrich_catalog --translate runs again. An
                # unchanged description keeps its translation across syncs.
                defaults["description_fa"] = ""
            product, is_new = Product.objects.update_or_create(slug=slug, defaults=defaults)
            counts["created" if is_new else "updated"] += 1
            if sync_stock and not is_new:
                # Supplier stock becomes sellable stock, applied as an audited
                # delta under a row lock (never overwrites a concurrent sale).
                delta = set_available_stock(
                    product=product,
                    target=int(snapshot["supplier_stock"]),
                    actor=None,
                    note=f"supplier sync {provider}",
                )
                if delta:
                    counts["stock_changed"] += 1
        if deactivate_missing:
            counts["deactivated"] += (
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
