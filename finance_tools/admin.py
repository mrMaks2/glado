from django.contrib import admin

from .models import FinanceReportRow


@admin.register(FinanceReportRow)
class FinanceReportRowAdmin(admin.ModelAdmin):
    list_display = ("user", "token", "report_date", "article_number", "revenue", "payout", "updated_at")
    list_filter = ("report_date", "updated_at")
    search_fields = ("article_number", "supplier_article", "product_name", "user__username", "token__token_name")

