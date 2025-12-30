from apps.accounts.models import UserModel

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin


@admin.register(UserModel)
class UserAdmin(BaseUserAdmin):
    """Admin configuration for UserModel"""

    list_per_page = 25

    # All the previous optimization code here...
    list_display = [
        "phone_number",
        "status",
        "role",
        "is_staff",
        "is_active",
        "is_superuser",
        "last_login",
        "updated_at",
        "created_at",
    ]

    search_fields = [
        "phone_number",
    ]

    list_filter = [
        "role",
        "status",
        "groups",
        "is_superuser",
    ]

    ordering = [
        "-created_at",
    ]

    readonly_fields = [
        "id",
        "last_login",
        "updated_at",
        "created_at",
        "is_superuser",
    ]

    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": (
                    "phone_number",
                    "role",
                    "status",
                    "password1",
                    "password2",
                ),
            },
        ),
    )

    fieldsets = (
        (
            "Basic Info",
            {
                "fields": (
                    "id",
                    "phone_number",
                    "password",
                )
            },
        ),
        (
            "Role & Status",
            {
                "fields": (
                    "role",
                    "status",
                    "is_superuser",
                )
            },
        ),
        (
            "Important Dates",
            {"fields": ("last_login", "created_at", "updated_at")},
        ),
        (
            "Permissions",
            {"classes": ("collapse",), "fields": ("groups", "user_permissions")},
        ),
    )
