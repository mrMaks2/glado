"""One persistent lock per cabinet/SKU, shared by price and bid writers.

Locks deliberately have no automatic expiry: a timed-out HTTP request may have
been accepted by WB. Reconciliation is required before another write.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from uuid import uuid4
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from common.frontend_api import json_safe
from workspaces.automation import AutomationBlocked
from .models import ProductExecutionLock


execution_owner = ContextVar("commercial_execution_owner", default="")


def reserve(token, articles, owner):
    articles = sorted({str(article) for article in articles if article})
    if not articles:
        raise AutomationBlocked(
            "Не установлен артикул изменения.", code="product_unknown"
        )
    with transaction.atomic():
        type(token).objects.select_for_update().get(pk=token.pk)
        locks = []
        for article in articles:
            lock, _ = ProductExecutionLock.objects.get_or_create(
                token=token, article_number=article
            )
            if lock.owner and lock.owner != owner:
                raise AutomationBlocked(
                    f"Товар {article} занят исполнением {lock.owner}. Сначала подтвердите результат WB.",
                    code="product_locked",
                )
            locks.append(lock)
        for lock in locks:
            lock.owner, lock.acquired_at = owner, timezone.now()
            lock.save(update_fields=["owner", "acquired_at"])


def release(owner):
    ProductExecutionLock.objects.filter(owner=owner).update(
        owner="", reference={}, acquired_at=None
    )


@contextmanager
def owned_execution(owner):
    marker = execution_owner.set(owner)
    try:
        yield
    finally:
        execution_owner.reset(marker)


def locked_write(kind):
    def decorate(function):
        @wraps(function)
        def wrapped(rule, decisions, *args, **kwargs):
            actionable = [
                item
                for item in decisions
                if item.get("status") != "skipped"
                and item.get("actionable") is not False
            ]
            if not actionable:
                return function(rule, decisions, *args, **kwargs)
            inherited = execution_owner.get()
            owner = inherited or f"{kind}:{uuid4()}"
            reserve(rule.token, [item.get("article_id") for item in actionable], owner)
            reference = {
                "kind": kind,
                "rule_id": rule.id,
                "decisions": json_safe(actionable),
                "state": "sending",
            }
            ProductExecutionLock.objects.filter(owner=owner).update(reference=reference)
            try:
                result = function(rule, decisions, *args, **kwargs)
            except Exception:
                # The sender may have succeeded before the connection was lost.
                ProductExecutionLock.objects.filter(owner=owner).update(
                    reference={**reference, "state": "unknown"}
                )
                raise
            if isinstance(result, dict) and result.get("skipped"):
                if not inherited:
                    release(owner)
                return result
            if isinstance(result, dict) and result.get("upload"):
                reference["upload_id"] = result["upload"].id
            ProductExecutionLock.objects.filter(owner=owner).update(
                reference={**reference, "state": "pending"}
            )
            return result

        return wrapped

    return decorate


def release_verified(token, articles, kind, *, upload_id=None, run_ids=None):
    candidates = ProductExecutionLock.objects.filter(
        token=token,
        article_number__in=[str(article) for article in articles],
        owner__startswith=f"{kind}:",
    )
    with transaction.atomic():
        for lock in candidates.select_for_update():
            reference = lock.reference or {}
            matches_upload = (
                kind == "repricer"
                and upload_id is not None
                and reference.get("upload_id") == upload_id
            )
            matches_runs = (
                kind == "autobidder"
                and bool(reference.get("run_ids"))
                and set(reference["run_ids"]).issubset(set(run_ids or []))
            )
            if matches_upload or matches_runs:
                lock.owner, lock.reference, lock.acquired_at = "", {}, None
                lock.save()


def attach_pending_bid_run(policy, run):
    article = str((run.after or {}).get("article_id") or "")
    with transaction.atomic():
        for lock in ProductExecutionLock.objects.select_for_update().filter(
            token=policy.cabinet.token,
            article_number=article,
            owner__startswith="autobidder:",
        ):
            reference = dict(lock.reference or {})
            matching = any(
                str(item.get("campaign_id")) == str(run.after.get("campaign_id"))
                and str(item.get("article_id")) == article
                and Decimal(str(item.get("new_bid")))
                == Decimal(str(run.after.get("bid")))
                for item in reference.get("decisions", [])
            )
            if matching:
                reference["run_ids"] = list(
                    dict.fromkeys([*(reference.get("run_ids") or []), run.id])
                )
                lock.reference = reference
                lock.save(update_fields=["reference"])
