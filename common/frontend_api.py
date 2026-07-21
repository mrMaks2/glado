import json
from datetime import date, datetime
from decimal import Decimal

from rest_framework.permissions import BasePermission

from accounts.entitlements import has_entitlement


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
    return has_entitlement(user)


class HasPremiumAccess(BasePermission):
    message = "Для доступа нужна активная подписка"

    def has_permission(self, request, view):
        return is_premium_user(request.user)


class IsSuperuser(BasePermission):
    message = "Доступно только суперпользователю"

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.is_superuser)


class HasFeatureAccess(BasePermission):
    """DRF permission backed by the canonical subscription feature catalogue."""

    feature = None

    def has_permission(self, request, view):
        return has_entitlement(request.user, self.feature)


def feature_permission(feature):
    """Build a named permission class suitable for ``permission_classes``."""

    class_name = "Has" + "".join(part.title() for part in feature.split("_")) + "Access"
    return type(
        class_name,
        (HasFeatureAccess,),
        {
            "feature": feature,
            "message": f"Функция «{feature}» недоступна на текущем тарифе",
            "__module__": __name__,
        },
    )


HasDashboardAccess = feature_permission("dashboard")
HasSalesFunnelAccess = feature_permission("sales_funnel")
HasDailyAnalyticsAccess = feature_permission("daily_analytics")
HasLeftoversAccess = feature_permission("leftovers")
HasUnitEconomicsAccess = feature_permission("unit_economics")
HasSearchSeoAccess = feature_permission("search_seo")
HasProductCardsAccess = feature_permission("product_cards")
HasAutoRepliesAccess = feature_permission("auto_replies")
HasRepricerAccess = feature_permission("repricer")
HasAutobidderAccess = feature_permission("autobidder")
HasAbTestsAccess = feature_permission("ab_tests")
HasTeamRolesAccess = feature_permission("team_roles")

