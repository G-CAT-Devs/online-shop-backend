from django.contrib import admin

from .models import Wallet, WalletTransaction


@admin.register(Wallet)
class WalletAdmin(admin.ModelAdmin):
    list_display = ["user", "balance", "currency", "updated_at"]
    search_fields = ["user__username", "user__email"]
    list_filter = ["currency"]
    readonly_fields = ["user", "balance", "currency", "created_at", "updated_at"]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(WalletTransaction)
class WalletTransactionAdmin(admin.ModelAdmin):
    list_display = ["wallet", "kind", "amount", "balance_after", "actor", "created_at"]
    list_filter = ["kind"]
    search_fields = ["wallet__user__username", "note"]
    readonly_fields = [
        "wallet",
        "kind",
        "amount",
        "balance_after",
        "note",
        "order",
        "actor",
        "created_at",
    ]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
