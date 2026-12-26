from django.contrib import admin

from .models import ABStatSnapshot, ABTest, ABTestInterval, ABTestLog, ABTestVariant


@admin.register(ABTest)
class ABTestAdmin(admin.ModelAdmin):
    list_display = ("name", "nm_id", "user", "status", "current_cycle", "created_at")
    list_filter = ("status", "rotation_mode", "final_action")
    search_fields = ("name", "nm_id", "user__username")


admin.site.register(ABTestVariant)
admin.site.register(ABTestInterval)
admin.site.register(ABStatSnapshot)
admin.site.register(ABTestLog)

