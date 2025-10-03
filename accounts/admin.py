from django.contrib import admin
from .models import UserProfile
from .models import Subscription

@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'subscription_plan', 'user_agreement', 'is_active')  # Добавьте нужные поля
    search_fields = ('user__username',)



admin.site.register(Subscription)