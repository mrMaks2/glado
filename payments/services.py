from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.db import transaction
from django.utils import timezone

from accounts.models import Subscription
from accounts.plans import PLAN_DEFINITIONS

from .models import Payment, SubscriptionChange


PLAN_RANK = {"trial": 0, "beginner": 1, "advanced": 2}


def _money(value):
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def payment_quote(user, plan_name, *, at=None):
    at = at or timezone.now()
    if plan_name not in Payment.SUBSCRIPTION_PLANS:
        raise ValueError("Неверный тариф")
    target = PLAN_DEFINITIONS[plan_name]
    subscription = Subscription.objects.filter(user=user).first()
    active = bool(subscription and subscription.is_active and subscription.end_date > at)

    if not active or subscription.plan in {"free", "expired", "trial"}:
        return {
            "action": "purchase",
            "previous_plan": subscription.plan if subscription else "",
            "amount": _money(target["amount"]),
            "effective_at": at,
            "period_end": at + timedelta(days=target["duration_days"]),
        }
    if subscription.plan == plan_name:
        return {
            "action": "renew",
            "previous_plan": subscription.plan,
            "amount": _money(target["amount"]),
            "effective_at": subscription.end_date,
            "period_end": subscription.end_date + timedelta(days=target["duration_days"]),
        }

    current_rank = PLAN_RANK.get(subscription.plan, -1)
    target_rank = PLAN_RANK.get(plan_name, -1)
    if target_rank < current_rank:
        return {
            "action": "downgrade",
            "previous_plan": subscription.plan,
            "amount": Decimal("0.00"),
            "effective_at": subscription.end_date,
            "period_end": subscription.end_date,
        }

    remaining_seconds = max(0, (subscription.end_date - at).total_seconds())
    period_seconds = target["duration_days"] * 86400
    difference = Decimal(str(target["amount"] - PLAN_DEFINITIONS[subscription.plan]["amount"]))
    amount = _money(max(Decimal("1.00"), difference * Decimal(str(remaining_seconds / period_seconds))))
    return {
        "action": "upgrade",
        "previous_plan": subscription.plan,
        "amount": amount,
        "effective_at": at,
        "period_end": subscription.end_date,
    }


@transaction.atomic
def activate_subscription(payment):
    """Idempotently apply one confirmed payment under row locks."""

    payment = Payment.objects.select_for_update().select_related("user").get(pk=payment.pk)
    if payment.status == "succeeded":
        return payment

    now = timezone.now()
    plan = PLAN_DEFINITIONS[payment.subscription_plan]
    subscription = Subscription.objects.select_for_update().filter(user=payment.user).first()
    previous_plan = subscription.plan if subscription else ""
    previous_end = subscription.end_date if subscription else None
    was_active = bool(subscription and subscription.is_active and subscription.end_date > now)

    if payment.action == "upgrade" and was_active:
        end_date = previous_end
        change_type = "upgraded"
    else:
        base_date = max(now, previous_end) if was_active else now
        end_date = base_date + timedelta(days=plan["duration_days"])
        change_type = "renewed" if was_active and previous_plan == payment.subscription_plan else "started"

    if subscription is None:
        subscription = Subscription.objects.create(
            user=payment.user,
            plan=payment.subscription_plan,
            end_date=end_date,
            is_active=True,
        )
    else:
        subscription.plan = payment.subscription_plan
        subscription.end_date = end_date
        subscription.is_active = True
        subscription.next_plan = None
        subscription.cancel_at_period_end = False
        subscription.save(
            update_fields=[
                "plan",
                "end_date",
                "is_active",
                "next_plan",
                "cancel_at_period_end",
                "updated_at",
            ]
        )

    payment.status = "succeeded"
    payment.previous_plan = previous_plan
    payment.period_start = now
    payment.period_end = end_date
    payment.save(
        update_fields=[
            "status",
            "previous_plan",
            "period_start",
            "period_end",
            "updated_at",
        ]
    )

    profile = payment.user.profile
    profile.subscription_plan = payment.subscription_plan
    profile.subscription_end = end_date
    profile.save(update_fields=["subscription_plan", "subscription_end"])

    SubscriptionChange.objects.create(
        user=payment.user,
        payment=payment,
        change_type=change_type,
        from_plan=previous_plan,
        to_plan=payment.subscription_plan,
        effective_at=now,
        details={"end_date": end_date.isoformat(), "amount": str(payment.amount)},
    )
    return payment


@transaction.atomic
def schedule_downgrade(user, plan_name):
    if plan_name not in Payment.SUBSCRIPTION_PLANS:
        raise ValueError("Неверный тариф")
    subscription = Subscription.objects.select_for_update().filter(user=user).first()
    if not subscription or not subscription.is_active or subscription.end_date <= timezone.now():
        raise ValueError("Нет активной подписки для изменения")
    if PLAN_RANK.get(plan_name, -1) >= PLAN_RANK.get(subscription.plan, -1):
        raise ValueError("Для повышения тарифа создайте платёж")
    subscription.next_plan = plan_name
    subscription.save(update_fields=["next_plan", "updated_at"])
    SubscriptionChange.objects.create(
        user=user,
        change_type="downgrade_scheduled",
        from_plan=subscription.plan,
        to_plan=plan_name,
        effective_at=subscription.end_date,
    )
    return subscription


@transaction.atomic
def apply_refund(payment, amount, *, refunded_at=None):
    """Idempotently record a partial/full refund and revoke only its entitlement."""

    payment = Payment.objects.select_for_update().select_related("user").get(pk=payment.pk)
    refunded_at = refunded_at or timezone.now()
    amount = min(_money(amount), payment.amount)
    if amount <= payment.refunded_amount:
        return payment

    payment.refunded_amount = amount
    payment.refunded_at = refunded_at
    is_full_refund = amount >= payment.amount
    if is_full_refund:
        payment.status = "REFUNDED"
    elif amount > 0:
        payment.status = "PARTIAL_REFUNDED"
    payment.save(update_fields=["refunded_amount", "refunded_at", "status", "updated_at"])

    if not is_full_refund:
        return payment

    subscription = Subscription.objects.select_for_update().filter(user=payment.user).first()
    matches_current_period = bool(
        subscription
        and subscription.is_active
        and subscription.plan == payment.subscription_plan
        and payment.period_end
        and subscription.end_date == payment.period_end
    )
    if matches_current_period:
        subscription.is_active = False
        subscription.cancel_at_period_end = False
        subscription.next_plan = None
        subscription.save(
            update_fields=["is_active", "cancel_at_period_end", "next_plan", "updated_at"]
        )
        profile = payment.user.profile
        profile.subscription_plan = "expired"
        profile.subscription_end = refunded_at
        profile.save(update_fields=["subscription_plan", "subscription_end"])

    SubscriptionChange.objects.get_or_create(
        payment=payment,
        change_type="refunded",
        defaults={
            "user": payment.user,
            "from_plan": payment.subscription_plan,
            "to_plan": "",
            "effective_at": refunded_at,
            "details": {"amount": str(amount), "entitlement_revoked": matches_current_period},
        },
    )
    return payment
