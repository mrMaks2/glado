from django.contrib import admin

from .models import (
    SubscriptionExpiryNotice,
    SupportConversation,
    SupportMessage,
    SupportReadState,
    SupportTelegramDelivery,
)


@admin.register(SupportConversation)
class SupportConversationAdmin(admin.ModelAdmin):
    list_display = ("id", "subject", "requester", "status", "legal_hold", "last_message_at")
    list_filter = ("status",)
    search_fields = ("subject", "requester__username", "requester__email")
    readonly_fields = ("created_at", "updated_at", "last_message_at")


@admin.register(SupportMessage)
class SupportMessageAdmin(admin.ModelAdmin):
    list_display = ("id", "conversation", "author_role", "sender", "created_at")
    list_filter = ("author_role",)
    search_fields = ("body", "sender__username", "sender__email")
    readonly_fields = ("created_at",)


admin.site.register(SupportReadState)
admin.site.register(SupportTelegramDelivery)
admin.site.register(SubscriptionExpiryNotice)
