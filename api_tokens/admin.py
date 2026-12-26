from django.contrib import admin

from .models import UserWBToken


@admin.register(UserWBToken)
class UserWBTokenAdmin(admin.ModelAdmin):
    list_display = ("id", "token_name", "user", "is_active", "deleted_at", "token_type")
    list_filter = ("is_active", "token_type", "deleted_at")
    search_fields = ("token_name", "seller_id", "user__username", "user__email")
    readonly_fields = ("token_hash", "created_at", "updated_at", "deleted_at")
    exclude = ("wb_api_token",)
    has_add_permission = False
