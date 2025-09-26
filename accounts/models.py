from django.contrib.auth.models import User as AuthUser
from django.db import models

class UserProfile(models.Model):
    SUB_PLANS = (('free', 'Бесплатный'), ('beginner', 'Начинающий'), ('advanced', 'Продвинутый'), ('expired', 'Истекший'))

    user = models.OneToOneField(AuthUser, on_delete=models.CASCADE, related_name='profile')
    subscription_plan = models.CharField(max_length=20, choices=SUB_PLANS, default='free', verbose_name='Тариф подписки')
    user_agreement = models.BooleanField(default=False, verbose_name='Пользовательское соглашение')
    is_active = models.BooleanField(default=True, verbose_name='Активность пользователя')

    class Meta:
        verbose_name = "Профиль пользователя"
        verbose_name_plural = "Профили пользователей"

class User(AuthUser):
    class Meta:
        proxy = True

    @property
    def profile(self):
        return UserProfile.objects.get_or_create(user=self)[0]

    @property
    def subscription_plan(self):
        return self.profile.subscription_plan

    @subscription_plan.setter
    def subscription_plan(self, value):
        profile = self.profile
        profile.subscription_plan = value
        profile.save()

    @property
    def is_active_custom(self):
        return self.profile.is_active

    @is_active_custom.setter
    def is_active_custom(self, value):
        profile = self.profile
        profile.is_active = value
        profile.save()

    @property
    def user_agreement(self):
        return self.profile.user_agreement

    @user_agreement.setter
    def user_agreement(self, value):
        profile = self.profile
        profile.user_agreement = value
        profile.save()