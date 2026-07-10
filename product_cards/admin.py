from django.contrib import admin

from .models import ProductCardSnapshot


@admin.register(ProductCardSnapshot)
class ProductCardSnapshotAdmin(admin.ModelAdmin):
    list_display = ("nm_id", "vendor_code", "user", "token", "captured_at")
    list_filter = ("captured_at",)
    search_fields = ("nm_id", "vendor_code", "user__username", "token__token_name")
    readonly_fields = ("captured_at", "fingerprint", "parameters", "data")
