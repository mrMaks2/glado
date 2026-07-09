from django.contrib import admin

from .models import ProductCost


@admin.register(ProductCost)
class ProductCostAdmin(admin.ModelAdmin):
    list_display = ("user", "article_number", "cost_price", "packaging_cost", "other_cost", "tax_rate", "updated_at")
    search_fields = ("article_number", "user__username")
    list_filter = ("updated_at",)

