import json
from datetime import date, datetime
from decimal import Decimal

from django.core.exceptions import ValidationError
from rest_framework.permissions import BasePermission

from accounts.entitlements import get_entitlement_context, has_entitlement
from accounts.plans import PLAN_DEFINITIONS
from common.wb_api import WB_FEATURE_TOKEN_REQUIREMENTS, get_user_wb_token, wb_token_access_profile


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
        if getattr(request.user, "is_superuser", False):
            return True

        entitlement = get_entitlement_context(request.user)
        if not entitlement.active or self.feature not in entitlement.features:
            plan_label = (
                "Административный"
                if entitlement.privileged
                else PLAN_DEFINITIONS.get(entitlement.plan, {}).get("name", "Бесплатный")
            )
            self.message = f"Функция недоступна на текущем тарифе. Текущий тариф: {plan_label}."
            return False

        from workspaces.access import user_has_workspace_capability

        if not getattr(request.user, "is_staff", False) and not user_has_workspace_capability(
            request.user,
            self.feature,
        ):
            self.message = "Ваша роль в организации не даёт доступа к этому инструменту."
            return False

        if self.feature not in WB_FEATURE_TOKEN_REQUIREMENTS:
            return True

        data = getattr(request, "data", {}) or {}
        query = getattr(request, "query_params", {}) or {}
        token_id = next(
            (
                source.get(key)
                for source in (data, query)
                for key in ("token_id", "token", "cabinet", "cab_num")
                if source.get(key) not in (None, "")
            ),
            None,
        )
        if token_id is None:
            return True

        try:
            token = get_user_wb_token(request.user, token_id)
        except ValidationError:
            return True
        access = wb_token_access_profile(token)
        if self.feature in access["capabilities"]:
            return True

        missing = access["missing_by_feature"].get(self.feature, [])
        suffix = f" Не хватает: {', '.join(missing)}." if missing else ""
        self.message = f"У токена «{token.token_name}» недостаточно прав для этого инструмента.{suffix}"
        return False


class HasWorkspaceCapability(BasePermission):
    capability = None
    message = "Ваша роль в организации не разрешает это действие."

    def has_permission(self, request, view):
        from workspaces.access import user_has_workspace_capability

        return user_has_workspace_capability(request.user, self.capability)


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


def workspace_capability_permission(capability):
    class_name = "HasWorkspace" + "".join(part.title() for part in capability.split("_")) + "Access"
    return type(
        class_name,
        (HasWorkspaceCapability,),
        {
            "capability": capability,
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
HasBillingAccess = workspace_capability_permission("billing")
HasTaskManagementAccess = workspace_capability_permission("manage_tasks")
HasAlertManagementAccess = workspace_capability_permission("manage_alerts")

