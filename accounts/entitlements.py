"""Single source of truth for subscription access and plan limits."""

from dataclasses import dataclass

from django.core.exceptions import ObjectDoesNotExist
from django.utils import timezone

from .plans import FEATURES, PLAN_DEFINITIONS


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

    definition = PLAN_DEFINITIONS.get(subscription.plan)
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


def get_entitlement_context(user, *, at=None):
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

    # Team members consume the subscription of the workspace owner. Importing
    # lazily keeps the subscription domain independent from workspace startup.
    from workspaces.models import Membership
    from workspaces.services import get_primary_workspace_membership

    primary_membership = get_primary_workspace_membership(user)
    if primary_membership and primary_membership.workspace.organization.owner_id != user.id:
        owner_context = _subscription_entitlement(primary_membership.workspace.organization.owner, at)
        if owner_context.active:
            return EntitlementContext(
                owner_context.active,
                owner_context.plan,
                owner_context.features,
                owner_context.limits,
                "workspace_subscription",
                owner_context.end_date,
            )

    own_context = _subscription_entitlement(user, at)
    if own_context.active:
        return own_context

    owner_ids = (
        Membership.objects.filter(user=user, is_active=True)
        .exclude(workspace__organization__owner=user)
        .values_list("workspace__organization__owner_id", flat=True)
        .distinct()
    )
    candidates = []
    for owner in user.__class__.objects.filter(id__in=owner_ids):
        context = _subscription_entitlement(owner, at)
        if context.active:
            candidates.append(context)
    if not candidates:
        return own_context
    priority = {"trial": 1, "beginner": 2, "advanced": 3}
    inherited = max(candidates, key=lambda item: (priority.get(item.plan, 0), item.end_date))
    return EntitlementContext(
        inherited.active,
        inherited.plan,
        inherited.features,
        inherited.limits,
        "workspace_subscription",
        inherited.end_date,
    )


def has_entitlement(user, feature=None, *, at=None):
    context = get_entitlement_context(user, at=at)
    if not context.active:
        return False
    return feature is None or feature in context.features


def plan_limit(user, limit_name, default=0):
    context = get_entitlement_context(user)
    if context.privileged:
        return None
    if not context.active:
        return default
    return context.limits.get(limit_name, default)
