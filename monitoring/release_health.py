"""Aggregate read-only signals. Never emit account, order or resource identifiers."""

from datetime import timedelta

from django.db.models import Count, F
from django.db.models.functions import Coalesce

from accounts.models import ExternalBudget
from payments.models import Payment
from statistics_app.models import HistorySync
from workspaces.models import AutomationRun


def release_health(now, budget_limit):
    # A future due date is normal while the WB rate limiter is in effect.
    overdue = HistorySync.objects.filter(
        due__lte=now - timedelta(minutes=15),
        token__is_active=True,
        token__deleted_at__isnull=True,
    ).exclude(phase__in=("done", "access", "error", "expired"))

    exhausted = budget_limit > 0 and ExternalBudget.objects.filter(
        month=now.date().replace(day=1),
        committed_kopecks__gte=budget_limit - F("reserved_kopecks"),
    ).exists()

    # Two distinct confirmations merit review. They can be legitimate renewals.
    repeated = (
        Payment.objects.filter(
            status__in=("CONFIRMED", "succeeded"),
        )
        .annotate(confirmed_at=Coalesce("entitlement_applied_at", "updated_at"))
        .filter(
            confirmed_at__gte=now - timedelta(minutes=10),
            confirmed_at__lte=now,
        )
        .exclude(tbank_payment_id="")
        .order_by()
        .values("user_id", "amount", "subscription_plan", "action")
        .annotate(charges=Count("tbank_payment_id", distinct=True))
        .filter(charges__gt=1)
    )
    pending = AutomationRun.objects.filter(
        status="pending", created_at__lte=now - timedelta(minutes=30)
    )
    return {
        "glado_imports_overdue": overdue.count(),
        "glado_external_budget_exhausted": int(exhausted),
        "glado_possible_repeat_charges": repeated.count(),
        "glado_automation_outcomes_unresolved": pending.count(),
    }

