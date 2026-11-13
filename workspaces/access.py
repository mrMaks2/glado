"""Canonical workspace role-to-capability policy."""

from .models import Membership


ROLE_LABELS = dict(Membership.ROLE_CHOICES)

FEATURE_CAPABILITIES = frozenset(
    {
        "dashboard",
        "sales_funnel",
        "daily_analytics",
        "leftovers",
        "unit_economics",
        "search_seo",
        "product_cards",
        "auto_replies",
        "repricer",
        "autobidder",
        "ab_tests",
        "team_roles",
    }
)

MANAGEMENT_CAPABILITIES = frozenset(
    {
        "billing",
        "manage_tokens",
        "manage_team",
        "manage_tasks",
        "manage_alerts",
        "manage_automation",
        "statistics_sync",
    }
)

ALL_WORKSPACE_CAPABILITIES = FEATURE_CAPABILITIES | MANAGEMENT_CAPABILITIES

ROLE_CAPABILITIES = {
    "owner": ALL_WORKSPACE_CAPABILITIES,
    "admin": ALL_WORKSPACE_CAPABILITIES,
    "analyst": frozenset(
        {
            "dashboard",
            "sales_funnel",
            "daily_analytics",
            "leftovers",
            "unit_economics",
            "search_seo",
            "manage_tasks",
        }
    ),
    "ads_manager": frozenset(
        {
            "dashboard",
            "sales_funnel",
            "daily_analytics",
            "autobidder",
            "ab_tests",
            "manage_tasks",
        }
    ),
    "price_manager": frozenset(
        {
            "dashboard",
            "sales_funnel",
            "daily_analytics",
            "unit_economics",
            "repricer",
            "manage_tasks",
        }
    ),
    "content_manager": frozenset(
        {
            "dashboard",
            "sales_funnel",
            "daily_analytics",
            "search_seo",
            "product_cards",
            "auto_replies",
            "ab_tests",
            "manage_tasks",
        }
    ),
    "viewer": frozenset(
        {
            "dashboard",
            "sales_funnel",
            "daily_analytics",
            "leftovers",
        }
    ),
}


def capabilities_for_role(role):
    return ROLE_CAPABILITIES.get(str(role or ""), frozenset())


def roles_for_capability(capability):
    return {
        role
        for role, capabilities in ROLE_CAPABILITIES.items()
        if capability in capabilities
    }


def get_user_workspace_membership(user):
    if not user or not getattr(user, "is_authenticated", False):
        return None
    from .services import get_primary_workspace_membership

    return get_primary_workspace_membership(user)


def user_has_workspace_capability(user, capability, *, membership=None):
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_staff", False) or getattr(user, "is_superuser", False):
        return True
    membership = membership or get_user_workspace_membership(user)
    # A personal workspace is created lazily. Until the first bootstrap request,
    # the account is still the owner of its own data rather than a role-less member.
    role = membership.role if membership else "owner"
    return capability in capabilities_for_role(role)


def workspace_access_context(user, *, membership=None):
    membership = membership or get_user_workspace_membership(user)
    privileged = bool(
        user
        and getattr(user, "is_authenticated", False)
        and (getattr(user, "is_staff", False) or getattr(user, "is_superuser", False))
    )
    role = membership.role if membership else ("owner" if user and user.is_authenticated else "")
    capabilities = ALL_WORKSPACE_CAPABILITIES if privileged else capabilities_for_role(role)
    return {
        "role": role,
        "role_label": ROLE_LABELS.get(role, ""),
        "capabilities": sorted(capabilities),
        "privileged": privileged,
    }


def workspace_billing_user(user, *, membership=None):
    membership = membership or get_user_workspace_membership(user)
    if membership:
        return membership.workspace.organization.owner
    return user
