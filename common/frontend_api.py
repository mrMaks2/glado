import json
from datetime import date, datetime
from decimal import Decimal

from django.utils import timezone
from rest_framework.permissions import BasePermission

from accounts.models import Subscription


def json_safe(value):
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(item) for item in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


def parse_payload(request):
    data = getattr(request, "data", None)
    if data is not None:
        if hasattr(data, "dict"):
            return data.dict()
        return dict(data)

    content_type = request.META.get("CONTENT_TYPE", "")
    if "application/json" in content_type:
        try:
            return json.loads(request.body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return {}
    return request.POST.copy()


def is_premium_user(user):
    if not user or not user.is_authenticated:
        return False
    if user.is_staff or user.is_superuser:
        return True

    try:
        subscription = getattr(user, "subscription", None)
        if subscription and subscription.is_active and subscription.end_date > timezone.now():
            return True
    except Subscription.DoesNotExist:
        pass

    try:
        profile = user.profile
        if profile.subscription_end and profile.subscription_end > timezone.now():
            return profile.subscription_plan not in ["free", "expired", None, ""]
        return profile.subscription_plan not in ["free", "expired", None, ""]
    except Exception:
        return False


class HasPremiumAccess(BasePermission):
    message = "Для доступа нужна активная подписка"

    def has_permission(self, request, view):
        return is_premium_user(request.user)

