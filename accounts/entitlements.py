"""Single source of truth for subscription access and plan limits."""

from dataclasses import dataclass

from django.core.exceptions import ObjectDoesNotExist
from django.utils import timezone

from .plans import FEATURES, subscription_plan_definition


@dataclass(frozen=True)
class EntitlementContext:
    active: bool
    plan: str
    features: frozenset[str]
    limits: dict
    reason: str
    end_date: object = None
    privileged: bool = False


def _subscription_entitlement(user, at):
    """Evaluate one account without consulting workspace memberships."""

    try:
        subscription = user.subscription
    except ObjectDoesNotExist:
        subscription = None

    if subscription is None:
        return EntitlementContext(False, "free", frozenset(), {}, "subscription_missing")
    if not subscription.is_active:
        return EntitlementContext(
            False,
            subscription.plan,
            frozenset(),
            {},
            "subscription_disabled",
            subscription.end_date,
        )
    if not subscription.end_date or subscription.end_date <= at:
        return EntitlementContext(
            False,
            subscription.plan,
            frozenset(),
            {},
            "subscription_expired",
            subscription.end_date,
        )

    definition = subscription_plan_definition(subscription, at=at)
    if not definition:
        return EntitlementContext(
            False,
            subscription.plan,
            frozenset(),
            {},
            "unknown_plan",
            subscription.end_date,
        )
    return EntitlementContext(
        True,
        subscription.plan,
        frozenset(definition["features"]),
        dict(definition["limits"]),
        "active_subscription",
        subscription.end_date,
    )


def get_entitlement_context(user, *, at=None, own_subscription=False):
    at = at or timezone.now()
    if not user or not getattr(user, "is_authenticated", False):
        return EntitlementContext(False, "free", frozenset(), {}, "anonymous")
    if not getattr(user, "is_active", False):
        return EntitlementContext(False, "free", frozenset(), {}, "user_disabled")
    if getattr(user, "is_staff", False) or getattr(user, "is_superuser", False):
        return EntitlementContext(
            True,
            "staff",
            frozenset(FEATURES),
            {"unlimited": True},
            "privileged_user",
            privileged=True,
        )

    if own_subscription:
        return _subscription_entitlement(user, at)

    # Team members consume the subscription of the workspace owner. Importing
    # lazily keeps the subscription domain independent from workspace startup.
    from workspaces.services import get_primary_workspace_membership

    primary_membership = get_primary_workspace_membership(user)
    if primary_membership and primary_membership.workspace.organization.owner_id != user.id:
        owner_context = _subscription_entitlement(primary_membership.workspace.organization.owner, at)
        return EntitlementContext(
                owner_context.active,
                owner_context.plan,
                owner_context.features,
                owner_context.limits,
                "workspace_subscription",
                owner_context.end_date,
        )

    return _subscription_entitlement(user, at)


def has_entitlement(user, feature=None, *, at=None, own_subscription=False):
    context = get_entitlement_context(user, at=at, own_subscription=own_subscription)
    if not context.active:
        return False
    return feature is None or feature in context.features


def plan_limit(user, limit_name, default=0, *, token=None, own_subscription=False):
    if token is not None:
        from .usage import token_billing_owner
        user = token_billing_owner(token)
        own_subscription = True
    context = get_entitlement_context(user, own_subscription=own_subscription)
    if context.privileged:
        return None
    if limit_name == "products":
        # Only an explicit unlimited grant on active Premium is unbounded.
        if not context.active or "products" not in context.limits:
            return 0
        limit = context.limits["products"]
        if limit is None:
            return None if context.plan == "advanced" else 0
        return limit if type(limit) is int and limit > 0 else 0
    if not context.active:
        return default
    return context.limits.get(limit_name, default)
