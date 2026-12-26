from django.contrib import admin

from .models import AutoReplyRule, FeedbackReplyLog


@admin.register(AutoReplyRule)
class AutoReplyRuleAdmin(admin.ModelAdmin):
    list_display = ("user", "token", "is_enabled", "ratings", "daily_limit", "last_run_at", "updated_at")
    list_filter = ("is_enabled", "updated_at")
    search_fields = ("user__username", "token__token_name")


@admin.register(FeedbackReplyLog)
class FeedbackReplyLogAdmin(admin.ModelAdmin):
    list_display = ("user", "token", "feedback_id", "nm_id", "rating", "status", "created_at")
    list_filter = ("status", "rating", "created_at")
    search_fields = ("feedback_id", "nm_id", "user__username")

