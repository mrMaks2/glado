from django.contrib import admin

from .models import ProductCardMediaVersion, ProductCardSnapshot


@admin.register(ProductCardSnapshot)
class ProductCardSnapshotAdmin(admin.ModelAdmin):
    list_display = ("nm_id", "vendor_code", "user", "token", "captured_at")
    list_filter = ("captured_at",)
    search_fields = ("nm_id", "vendor_code", "user__username", "token__token_name")
    readonly_fields = ("captured_at", "fingerprint", "parameters", "data")


@admin.register(ProductCardMediaVersion)
class ProductCardMediaVersionAdmin(admin.ModelAdmin):
    list_display = ("nm_id", "media_type", "photo_number", "status", "user", "token", "size", "created_at")
    list_filter = ("media_type", "status", "created_at")
    search_fields = ("nm_id", "original_name", "source_url", "sha256", "user__username", "token__token_name")
    readonly_fields = (
        "storage_key",
        "file",
        "original_name",
        "content_type",
        "size",
        "sha256",
        "source_url",
        "status",
        "wb_response",
        "error",
        "created_at",
    )
