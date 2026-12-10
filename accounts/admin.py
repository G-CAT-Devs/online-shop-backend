from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import User, UserProfile


class CustomUserAdmin(UserAdmin):
    fieldsets = (
        *UserAdmin.fieldsets,
        (
            "Custom Fields",
            {
                "fields": ("profile_image",),
            },
        ),
    )

    list_display = ("username", "email", "first_name", "last_name", "is_staff")


admin.site.register(User, CustomUserAdmin)


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "telegram_id", "created_at")
    list_filter = ("created_at",)
    search_fields = ("user__username", "telegram_id")
    readonly_fields = ("created_at",)
