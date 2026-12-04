from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import path, reverse

from .models import Category, InventoryMovement, Order, OrderItem, Product
from .services import adjust_stock


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ["name", "slug", "is_active"]
    list_filter = ["is_active"]
    search_fields = ["name", "slug"]
    prepopulated_fields = {"slug": ["name"]}


class StockAdjustmentForm(forms.Form):
    delta = forms.IntegerField(help_text="Positive to add available stock, negative to remove it.")
    note = forms.CharField(max_length=300, strip=True, help_text="Required reason for the change.")

    def clean_delta(self):
        value = self.cleaned_data["delta"]
        if value == 0:
            raise forms.ValidationError("Adjustment must not be zero.")
        return value


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ["name", "category", "kind", "price", "currency", "stock_quantity", "is_active"]
    list_filter = ["is_active", "category", "kind", "currency", "provider"]
    search_fields = ["name", "slug", "external_sku"]
    prepopulated_fields = {"slug": ["name"]}
    readonly_fields = ["stock_quantity", "committed_quantity", "stock_adjustment"]

    def save_model(self, request, obj, form, change):
        if not change:
            return super().save_model(request, obj, form, change)
        # Never write inventory loaded before a concurrent reservation back to
        # the database. Updating only editable catalog columns avoids relying on
        # SELECT FOR UPDATE, which SQLite does not implement.
        catalog_fields = [
            field.name
            for field in obj._meta.concrete_fields
            if field.editable and not field.primary_key
        ]
        obj.save(update_fields=[*catalog_fields, "updated_at"])

    @admin.display(description="Stock adjustment")
    def stock_adjustment(self, obj):
        if not obj.pk or obj._state.adding:
            return "Save first, then use the Adjust stock button."
        from django.utils.html import format_html

        return format_html(
            '<a class="button" href="{}">Adjust stock</a>',
            reverse("admin:shop_product_adjust_stock", args=[obj.pk]),
        )

    def get_urls(self):
        return [
            path(
                "<uuid:object_id>/adjust-stock/",
                self.admin_site.admin_view(self.adjust_stock_view),
                name="shop_product_adjust_stock",
            ),
            *super().get_urls(),
        ]

    def adjust_stock_view(self, request, object_id):
        product = get_object_or_404(Product, pk=object_id)
        if not self.has_change_permission(request, product):
            raise PermissionDenied
        form = StockAdjustmentForm(request.POST or None)
        if request.method == "POST" and form.is_valid():
            try:
                adjust_stock(
                    product=product,
                    delta=form.cleaned_data["delta"],
                    note=form.cleaned_data["note"],
                    actor=request.user,
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                self.message_user(request, "Stock adjustment recorded.", messages.SUCCESS)
                return HttpResponseRedirect(reverse("admin:shop_product_change", args=[product.pk]))
        context = {
            **self.admin_site.each_context(request),
            "title": "Adjust product stock",
            "opts": self.model._meta,
            "original": product,
            "form": form,
        }
        return render(request, "shop/admin/adjust_stock.html", context)


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    can_delete = False
    fields = [
        "product",
        "product_name",
        "quantity",
        "unit_price",
        "total_price",
        "provider",
        "external_sku",
    ]
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Order)
class OrderAdmin(ReadOnlyAdmin):
    list_display = ["id", "user", "status", "total_amount", "currency", "created_at"]
    list_filter = ["status", "currency"]
    search_fields = ["id", "user__username"]
    readonly_fields = [
        "id",
        "user",
        "status",
        "total_amount",
        "currency",
        "created_at",
        "updated_at",
    ]
    inlines = [OrderItemInline]


@admin.register(InventoryMovement)
class InventoryMovementAdmin(ReadOnlyAdmin):
    list_display = ["product", "kind", "delta", "order", "actor", "created_at"]
    list_filter = ["kind"]
    readonly_fields = ["product", "kind", "delta", "order", "actor", "note", "created_at"]


# Idempotency and individual order items are deliberately not separately
# editable in admin: these are immutable transactional records.
