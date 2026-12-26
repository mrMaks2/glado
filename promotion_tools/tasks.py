import logging
from decimal import Decimal

from celery import shared_task
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from common.frontend_api import json_safe
from common.wb_api import WBAPIError, is_demo_token
from .models import AutoBidderLog, AutoBidderRule
from .services import (
    AutobidderSafetyError,
    enforce_daily_budget_guard,
    ensure_rule_budget_available,
    pause_campaigns_for_budget,
    run_autobidder_rule,
    send_bid_updates,
)
from workspaces.automation import AutomationBlocked, ensure_automation_allowed, policy_for_token, record_automation_run
from workspaces.models import AutomationRun, Membership


logger = logging.getLogger(__name__)


def _autobidder_entity_id(item):
    return f"{item.get('campaign_id')}:{item.get('article_id')}:{item.get('placement') or 'unknown'}"


@shared_task(bind=True, max_retries=5)
def reconcile_autobidder_runs(self, rule_id, run_ids, *, snapshot_key=""):
    rule = AutoBidderRule.objects.select_related("token").get(pk=rule_id)
    runs = list(AutomationRun.objects.filter(pk__in=run_ids, status="pending"))
    if not runs:
        return {"success": True, "status": "already_reconciled"}
    try:
        from .services import fetch_campaign_states

        states = fetch_campaign_states(rule)
    except Exception as exc:
        if self.request.retries < self.max_retries:
            raise self.retry(exc=exc, countdown=min(180, 35 * (self.request.retries + 1)))
        states = {}

    verified = []
    pending = []
    for run in runs:
        campaign_id = str((run.after or {}).get("campaign_id") or "")
        article_id = str((run.after or {}).get("article_id") or "")
        expected = Decimal(str((run.after or {}).get("bid") or 0)).quantize(Decimal("0.01"))
        actual = ((states.get(campaign_id) or {}).get("bids") or {}).get(article_id)
        if actual is not None and abs(Decimal(str(actual)) - expected) <= Decimal("0.01"):
            verified.append(run)
        else:
            pending.append(run)

    if pending and self.request.retries < self.max_retries:
        raise self.retry(countdown=min(180, 35 * (self.request.retries + 1)))

    now = timezone.now()
    for run in verified:
        if run.rollback_of_id:
            run.status = "rolled_back"
            run.can_rollback = False
        else:
            run.status = "applied"
            run.can_rollback = True
        run.save(update_fields=["status", "can_rollback"])
        AutoBidderLog.objects.filter(
            rule=rule,
            campaign_id=(run.after or {}).get("campaign_id", ""),
            article_id=(run.after or {}).get("article_id", ""),
            new_bid=(run.after or {}).get("bid", 0),
            status="processing",
        ).update(status="applied", error="")
    for run in pending:
        run.status = "error"
        run.can_rollback = False
        run.reason = f"{run.reason}\nWB не подтвердил ставку после обновления".strip()
        run.save(update_fields=["status", "can_rollback", "reason"])
        AutoBidderLog.objects.filter(
            rule=rule,
            campaign_id=(run.after or {}).get("campaign_id", ""),
            article_id=(run.after or {}).get("article_id", ""),
            new_bid=(run.after or {}).get("bid", 0),
            status="processing",
        ).update(status="rejected", error="WB не подтвердил новую ставку")
    from unit_economics.execution_locks import release_verified
    release_verified(rule.token, [(run.after or {}).get("article_id") for run in verified], "autobidder", run_ids=[run.id for run in verified])
    if verified:
        rule.last_applied_at = now
        rule.last_snapshot_key = snapshot_key
        rule.save(update_fields=["last_applied_at", "last_snapshot_key", "updated_at"])
    return {
        "success": not pending,
        "status": "applied" if not pending else "partial" if verified else "failed",
        "verified": [run.entity_id for run in verified],
        "failed": [run.entity_id for run in pending],
    }


@shared_task
def process_enabled_autobidder_rules():
    results = []
    rules = AutoBidderRule.objects.select_related("user", "token").filter(
        is_enabled=True,
        token__deleted_at__isnull=True,
        token__is_active=True,
    )
    for rule in rules:
        try:
            policy = policy_for_token(rule.token, "autobidder")
            preview = run_autobidder_rule(rule, dry_run=True)
            if policy.dry_run_by_default:
                for item in preview.get("decisions", []):
                    record_automation_run(
                        policy,
                        actor=rule.user,
                        entity_id=_autobidder_entity_id(item),
                        before={
                            "bid": item.get("old_bid"),
                            "campaign_id": item.get("campaign_id"),
                            "article_id": item.get("article_id"),
                            "placement": item.get("placement"),
                        },
                        after={
                            "bid": item.get("new_bid"),
                            "campaign_id": item.get("campaign_id"),
                            "article_id": item.get("article_id"),
                            "placement": item.get("placement"),
                        },
                        reason=f"{item.get('decision', 'scheduled autobidder')} · политика preview-only",
                        status="preview" if item.get("actionable") is not False else "blocked",
                    )
                results.append(
                    {"rule_id": rule.id, "status": "preview", "decisions": len(preview.get("decisions", []))}
                )
                continue
            entity_changes = [
                {
                    "entity_id": _autobidder_entity_id(item),
                    "percent": abs(item["new_bid"] - item["old_bid"]) / item["old_bid"] * 100,
                }
                for item in preview.get("decisions", [])
                if item.get("old_bid") and item.get("actionable") is not False
            ]
            ensure_rule_budget_available(rule, preview)
            ensure_automation_allowed(
                policy,
                dry_run=False,
                change_percent=max((item["percent"] for item in entity_changes), default=0),
                entity_changes=entity_changes,
                target_values=[
                    item.get("new_bid")
                    for item in preview.get("decisions", [])
                    if item.get("actionable") is not False
                ],
                projected_budget=(preview.get("budget") or {}).get("spent"),
            )
            result = run_autobidder_rule(rule, dry_run=False, prepared=preview)
            applied = result.get("status") == "applied"
            pending = result.get("status") == "processing"
            pending_run_ids = []
            for item in result.get("decisions", []):
                item_applied = applied and item.get("actionable") is not False
                item_pending = pending and item.get("actionable") is not False
                run = record_automation_run(
                    policy,
                    actor=rule.user,
                    entity_id=_autobidder_entity_id(item),
                    before={
                        "bid": item.get("old_bid"),
                        "campaign_id": item.get("campaign_id"),
                        "article_id": item.get("article_id"),
                        "placement": item.get("placement"),
                    },
                    after={
                        "bid": item.get("new_bid"),
                        "campaign_id": item.get("campaign_id"),
                        "article_id": item.get("article_id"),
                        "placement": item.get("placement"),
                    },
                    reason=item.get("decision", "scheduled autobidder"),
                    status=(
                        "blocked"
                        if item.get("actionable") is False
                        else "pending"
                        if item_pending
                        else "applied"
                        if item_applied
                        else "error"
                    ),
                    can_rollback=item_applied,
                )
                if item_pending:
                    pending_run_ids.append(run.id)
            if pending_run_ids:
                reconcile_autobidder_runs.apply_async(
                    args=[rule.id, pending_run_ids],
                    kwargs={"snapshot_key": result.get("snapshot_key") or ""},
                    countdown=35,
                    queue="automation",
                )
            results.append({"rule_id": rule.id, "status": result.get("status"), "decisions": len(result.get("decisions", []))})
        except AutomationBlocked as exc:
            if exc.code == "daily_budget_exceeded":
                try:
                    pause_campaigns_for_budget(rule, preview.get("active_campaign_ids"))
                except (AutobidderSafetyError, WBAPIError):
                    logger.exception("Failed to pause autobidder rule %s after policy budget limit", rule.id)
            results.append({"rule_id": rule.id, "blocked": str(exc), "code": exc.code})
        except AutobidderSafetyError as exc:
            results.append({"rule_id": rule.id, "blocked": str(exc), "code": exc.code})
        except Exception as exc:
            logger.exception("Scheduled autobidder rule %s failed", rule.id)
            results.append({"rule_id": rule.id, "error": str(exc)})
    return results


@shared_task
def guard_autobidder_daily_budgets():
    results = []
    rules = AutoBidderRule.objects.select_related("user", "token").filter(
        is_enabled=True,
        daily_budget__gt=0,
        token__deleted_at__isnull=True,
        token__is_active=True,
    )
    for rule in rules:
        try:
            result = enforce_daily_budget_guard(rule)
            results.append({"rule_id": rule.id, **result})
        except AutobidderSafetyError as exc:
            # Если телеметрия расхода пропала, безопаснее попытаться остановить кампании,
            # чем продолжать тратить бюджет вслепую.
            try:
                pause_campaigns_for_budget(rule)
            except Exception:
                logger.exception("Failed to pause rule %s after budget telemetry error", rule.id)
            logger.warning("Autobidder budget guard blocked rule %s: %s", rule.id, exc)
            results.append({"rule_id": rule.id, "blocked": str(exc), "code": exc.code})
        except Exception as exc:
            logger.exception("Autobidder budget guard failed for rule %s", rule.id)
            results.append({"rule_id": rule.id, "error": str(exc)})
    return json_safe(results)


@shared_task
def execute_autobidder_rollback(run_id, actor_id, *, request_id=""):
    actor = get_user_model().objects.get(pk=actor_id)
    with transaction.atomic():
        run = (
            AutomationRun.objects.select_for_update()
            .select_related("policy__cabinet__token")
            .get(pk=run_id, policy__automation_type="autobidder")
        )
        if not Membership.objects.filter(
            workspace=run.policy.workspace,
            user=actor,
            is_active=True,
            role__in=("owner", "admin", "ads_manager"),
        ).exists():
            return {"success": False, "error": "Недостаточно прав для отката", "code": "forbidden"}
        if not run.can_rollback or run.status != "applied":
            return {"success": False, "error": "Это изменение уже нельзя откатить", "code": "not_rollbackable"}
        newer_run_exists = AutomationRun.objects.filter(
            Q(created_at__gt=run.created_at) | Q(created_at=run.created_at, pk__gt=run.pk),
            policy=run.policy,
            entity_id=run.entity_id,
            status="applied",
        ).exists()
        if newer_run_exists:
            return {
                "success": False,
                "error": "Ставка уже изменялась после этого запуска; откат отменён",
                "code": "state_changed",
            }

        token = run.policy.cabinet.token
        rule = AutoBidderRule.objects.filter(user=token.user, token=token).order_by("id").first()
        if not rule:
            return {"success": False, "error": "Правило автобиддера не найдено", "code": "not_found"}
        campaign_id = str(run.before.get("campaign_id") or run.after.get("campaign_id") or "")
        article_id = str(
            run.before.get("article_id")
            or run.after.get("article_id")
            or (run.entity_id.split(":")[1] if run.entity_id.count(":") >= 2 else run.entity_id)
        )
        run.can_rollback = False
        run.save(update_fields=["can_rollback"])
        snapshot = {
            "run": run,
            "token": token,
            "rule": rule,
            "campaign_id": campaign_id,
            "article_id": article_id,
        }

    try:
        from .services import fetch_campaign_states

        expected_current = Decimal(str(snapshot["run"].after.get("bid") or 0)).quantize(Decimal("0.01"))
        if is_demo_token(snapshot["token"]):
            actual_current = expected_current
        else:
            states = fetch_campaign_states(snapshot["rule"])
            actual_current = ((states.get(snapshot["campaign_id"]) or {}).get("bids") or {}).get(
                snapshot["article_id"]
            )
            if actual_current is None or abs(Decimal(str(actual_current)) - expected_current) > Decimal("0.01"):
                raise RuntimeError("Ставка уже изменена в WB вручную или другим сервисом")
        decision = {
            "article_id": snapshot["article_id"],
            "campaign_id": snapshot["campaign_id"],
            "old_bid": snapshot["run"].after.get("bid") or 0,
            "new_bid": snapshot["run"].before.get("bid") or 0,
            "placement": snapshot["run"].before.get("placement") or snapshot["rule"].placement,
            "decision": f"rollback automation run {snapshot['run'].id}",
            "metrics": {"source": "automation_journal"},
            "actionable": True,
        }
        if not decision["new_bid"]:
            raise ValueError("Предыдущее значение ставки отсутствует")
        if not is_demo_token(snapshot["token"]):
            send_bid_updates(snapshot["rule"], [decision])

        AutoBidderLog.objects.create(
            user=snapshot["token"].user,
            token=snapshot["token"],
            rule=snapshot["rule"],
            campaign_id=snapshot["campaign_id"],
            article_id=snapshot["article_id"],
            old_bid=decision["old_bid"],
            new_bid=decision["new_bid"],
            decision=decision["decision"],
            metrics=decision["metrics"],
            status="applied" if is_demo_token(snapshot["token"]) else "processing",
        )
        rollback = record_automation_run(
            snapshot["run"].policy,
            actor=actor,
            entity_id=snapshot["run"].entity_id,
            before=snapshot["run"].after,
            after=snapshot["run"].before,
            reason=f"Явный откат запуска {snapshot['run'].id}",
            status="rolled_back" if is_demo_token(snapshot["token"]) else "pending",
            request_id=request_id,
            rollback_of=snapshot["run"],
        )
        if not is_demo_token(snapshot["token"]):
            reconcile_autobidder_runs.apply_async(
                args=[snapshot["rule"].id, [rollback.id]],
                kwargs={"snapshot_key": ""},
                countdown=35,
                queue="automation",
            )
        return json_safe(
            {
                "success": True,
                "rollback_run_id": rollback.id,
                "source": "automation_journal",
                "status": "rolled_back" if is_demo_token(snapshot["token"]) else "processing",
            }
        )
    except Exception as exc:
        AutomationRun.objects.filter(pk=snapshot["run"].pk, status="applied").update(can_rollback=True)
        return {"success": False, "error": str(exc), "code": "state_changed"}
