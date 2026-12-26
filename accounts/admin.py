# admin.py
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.models import User as AuthUser
from .models import User, UserProfile, TrafficSource, Subscription

# Отменяем регистрацию стандартной модели User
admin.site.unregister(AuthUser)

# Регистрируем proxy модель с кастомной админкой
@admin.register(User)
class UserAdmin(BaseUserAdmin):
    list_display = ('username', 'email', 'first_name', 'last_name', 
                   'subscription_plan', 'is_active_custom', 'is_staff', 'date_joined')
    list_filter = ('profile__subscription_plan', 'profile__is_active', 
                  'is_staff', 'is_superuser', 'groups')
    
    def subscription_plan(self, obj):
        return obj.profile.subscription_plan
    subscription_plan.short_description = 'Тариф'
    
    def is_active_custom(self, obj):
        return obj.profile.is_active
    is_active_custom.short_description = 'Активен'
    is_active_custom.boolean = True

@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'subscription_plan', 'pending_email', 'user_agreement', 'is_active', 'email_verified_at', 'email_verification_pending', 'subscription_end')
    search_fields = ('user__username', 'user__email', 'pending_email')
    list_filter = ('subscription_plan', 'is_active', 'user_agreement', 'email_verification_pending', 'email_verified_at')

@admin.register(TrafficSource)
class TrafficSourceAdmin(admin.ModelAdmin):
    list_display = ['user', 'utm_source', 'utm_medium', 'is_human', 'converted', 'first_visit']
    list_filter = ['is_human', 'utm_source', 'utm_medium', 'converted', 'first_visit']
    search_fields = ['user__username', 'visitor_id', 'utm_source', 'utm_campaign']
    readonly_fields = ['first_visit', 'last_activity']
    
    def get_queryset(self, request):
        return super().get_queryset(request).select_related('user')

admin.site.register(Subscription)
