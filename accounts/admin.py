from django.contrib import admin
from .models import UserProfile, TrafficSource, Subscription

@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'subscription_plan', 'user_agreement', 'is_active')
    search_fields = ('user__username',)

@admin.register(TrafficSource)
class TrafficSourceAdmin(admin.ModelAdmin):
    list_display = ['user', 'utm_source', 'utm_medium', 'converted', 'first_visit']
    list_filter = ['utm_source', 'utm_medium', 'converted', 'first_visit']
    search_fields = ['user__username', 'utm_source', 'utm_campaign']
    readonly_fields = ['first_visit', 'last_activity']
    
    def get_queryset(self, request):
        return super().get_queryset(request).select_related('user')

admin.site.register(Subscription)