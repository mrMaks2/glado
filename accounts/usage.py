"""Finite parser allowances shared by all members of the cabinet's organization.

Reservations are taken before browser startup. Unknown worker outcomes consume
their full reservation; they are never automatically released as free work.
"""
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from .models import ExternalBudget, ResourceReservation, Subscription
from .plans import PLAN_DEFINITIONS


class ResourceLimitExceeded(Exception):
    code = "resource_limit"


# Deliberately empty in this release. Adding a live source requires a reviewed
# contract, constrained egress and its own rate/retention policy in code.
REVIEWED_SOURCES = frozenset()


def stop_public_source(source):
    from django.core.cache import cache
    from common.wb_transport import simulator_url
    if not simulator_url():
        cache.set(f"glado:source:stopped:{source}", True, timeout=None)


def public_data_authorized(source="storefront"):
    from common.wb_transport import simulator_url
    from urllib.parse import urlsplit
    if source not in {"storefront", "search"}:
        return False
    if not (settings.PARSER_BILLING_CAP_VERIFIED and settings.EXTERNAL_MONTHLY_BUDGET_KOPECKS > 0
            and settings.PARSER_RUN_RESERVE_KOPECKS > 0):
        return False
    base = simulator_url()
    if base:
        return (getattr(settings, "WB_ISOLATED_PUBLIC_FIXTURES", False)
                and urlsplit(base).hostname in {"localhost", "127.0.0.1", "::1", "wb-simulator"})
    from django.core.cache import cache
    return (settings.PUBLIC_DATA_ACCESS_VERIFIED and source in REVIEWED_SOURCES
            and not cache.get(f"glado:source:stopped:{source}"))


def token_billing_owner(token):
    try:
        return token.cabinet.workspace.organization.owner
    except (ObjectDoesNotExist, AttributeError):
        return token.user


def allowance_period(subscription, at):
    # Anchor to creation, never to the mutable end date. Early renewals and
    # upgrades cannot reset consumed units; trial gets one finite bucket.
    days = PLAN_DEFINITIONS.get(subscription.plan, PLAN_DEFINITIONS["beginner"])["duration_days"]
    anchor = subscription.usage_anchor_at or subscription.start_date
    elapsed = max(0, (at - anchor).total_seconds())
    start = anchor + timedelta(days=int(elapsed // (days * 86400)) * days)
    return start, min(start + timedelta(days=days), subscription.end_date)


@transaction.atomic
def reserve_operator_parser_run(actor, operation_key, *, at=None, source="storefront"):
    if not public_data_authorized(source):
        raise ResourceLimitExceeded("Подключение публичных данных ещё не проверено. Данные API остаются доступны.")
    at = at or timezone.now()
    actor = get_user_model().objects.select_for_update().get(pk=actor.pk)
    if not actor.is_active or not actor.is_superuser:
        raise ResourceLimitExceeded("Диагностика доступна только владельцу сервиса")
    existing = ResourceReservation.objects.filter(owner=actor, resource="operator_parser_runs", operation_key=operation_key).first()
    if existing:
        return existing, False
    month = at.date().replace(day=1)
    ExternalBudget.objects.get_or_create(month=month)
    budget = ExternalBudget.objects.select_for_update().get(month=month)
    cost = int(getattr(settings, "PARSER_RUN_RESERVE_KOPECKS", 2000))
    cap = int(getattr(settings, "EXTERNAL_MONTHLY_BUDGET_KOPECKS", 0))
    if cost <= 0 or budget.committed_kopecks + budget.reserved_kopecks + cost > cap:
        raise ResourceLimitExceeded("Диагностика приостановлена: достигнут бюджет сервиса")
    budget.reserved_kopecks += cost
    budget.save(update_fields=["reserved_kopecks"])
    return ResourceReservation.objects.create(
        owner=actor, resource="operator_parser_runs", operation_key=operation_key,
        period_start=at, period_end=at+timedelta(days=1), budget_month=month,
        cost_kopecks=cost, expires_at=at+timedelta(minutes=35),
    ), True


@transaction.atomic
def reserve_parser_run(token, operation_key, *, at=None, source="storefront"):
    if not public_data_authorized(source):
        raise ResourceLimitExceeded("Подключение публичных данных ещё не проверено. Данные API остаются доступны.")
    at = at or timezone.now()
    owner = token_billing_owner(token)
    get_user_model().objects.select_for_update().get(pk=owner.pk)
    existing = ResourceReservation.objects.filter(owner=owner, resource="parser_runs", operation_key=operation_key).first()
    if existing:
        return existing, False
    subscription = Subscription.objects.select_for_update().filter(user=owner).first()
    if not owner.is_active or not token.is_active or token.deleted_at or not subscription or not subscription.is_active or subscription.end_date <= at:
        raise ResourceLimitExceeded("Нет активной подписки для публичной проверки цен")
    definition = PLAN_DEFINITIONS.get(subscription.plan, {})
    limit = definition.get("limits", {}).get("parser_runs", 0)
    start, end = allowance_period(subscription, at)
    consumed = ResourceReservation.objects.filter(owner=owner, resource="parser_runs", period_start=start).exclude(state="released").count()
    parallel = ResourceReservation.objects.filter(owner=owner, state="reserved").count()
    if consumed >= limit or parallel >= 1:
        raise ResourceLimitExceeded("Лимит публичных проверок исчерпан или проверка уже выполняется")
    month = at.date().replace(day=1)
    ExternalBudget.objects.get_or_create(month=month)
    budget = ExternalBudget.objects.select_for_update().get(month=month)
    cost = int(getattr(settings, "PARSER_RUN_RESERVE_KOPECKS", 300))
    cap = int(getattr(settings, "EXTERNAL_MONTHLY_BUDGET_KOPECKS", 0))
    if cost <= 0 or budget.committed_kopecks + budget.reserved_kopecks + cost > cap:
        raise ResourceLimitExceeded("Публичные проверки приостановлены: достигнут бюджет сервиса")
    budget.reserved_kopecks += cost
    budget.save(update_fields=["reserved_kopecks"])
    reservation = ResourceReservation.objects.create(
        owner=owner, subscription=subscription, token=token, resource="parser_runs", operation_key=operation_key,
        period_start=start, period_end=end, budget_month=month, cost_kopecks=cost,
        expires_at=at + timedelta(minutes=35),
    )
    return reservation, True


@transaction.atomic
def finish_parser_run(reservation_id, *, outcome, elapsed_ms=0, release=False):
    reservation = ResourceReservation.objects.select_for_update().get(pk=reservation_id)
    if reservation.state != "reserved":
        return reservation
    budget = ExternalBudget.objects.select_for_update().get(month=reservation.budget_month)
    budget.reserved_kopecks -= reservation.cost_kopecks
    if not release:
        budget.committed_kopecks += reservation.cost_kopecks
    budget.save(update_fields=["reserved_kopecks", "committed_kopecks"])
    reservation.state = "released" if release else "committed"
    reservation.outcome = outcome[:32]
    reservation.elapsed_ms = max(0, int(elapsed_ms))
    reservation.save(update_fields=["state", "outcome", "elapsed_ms"])
    return reservation


def recover_expired_reservations(*, at=None):
    ids = ResourceReservation.objects.filter(state="reserved", expires_at__lte=at or timezone.now()).values_list("pk", flat=True)
    for pk in ids.iterator():
        finish_parser_run(pk, outcome="worker_outcome_unknown")


def usage_summary(owner, *, at=None):
    at = at or timezone.now()
    subscription = Subscription.objects.filter(user=owner).first()
    if not subscription:
        return None
    start, end = allowance_period(subscription, at)
    rows = ResourceReservation.objects.filter(owner=owner, resource="parser_runs", period_start=start)
    used = rows.filter(state="committed").count()
    reserved = rows.filter(state="reserved").count()
    limit = PLAN_DEFINITIONS.get(subscription.plan, {}).get("limits", {}).get("parser_runs", 0)
    return {"resource": "parser_runs", "label": "Проверка цен на витрине и позиций в поиске WB", "used": used,
            "reserved": reserved, "limit": limit, "remaining": max(0, limit-used-reserved),
            "period_start": start, "renews_at": end,
            "warning": used + reserved >= limit * 0.8,
            "enabled": public_data_authorized() or public_data_authorized("search"),
            "storefront_enabled": public_data_authorized(),
            "search_enabled": public_data_authorized("search"),
            "policy": "Общая квота: одна загрузка витрины WB либо один HTTP-запрос публичного поиска, включая повторы и ошибки. Автоматических доплат нет."}
