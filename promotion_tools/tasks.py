import logging

from celery import shared_task
from django.contrib.auth import get_user_model
from django.db import transaction

from common.frontend_api import json_safe
from common.wb_api import WBAPIError, is_demo_token
from .models import AutoBidderLog, AutoBidderRule
from .services import (
    AutobidderSafetyError,
    enforce_daily_budget_guard,
    ensure_rule_budget_available,
    pause_campaigns_for_budget,
    resume_budget_paused_campaigns,
    run_autobidder_rule,
    send_bid_updates,
)
from workspaces.automation import AutomationBlocked, ensure_automation_allowed, policy_for_token, record_automation_run
from workspaces.models import AutomationRun, Membership


logger = logging.getLogger(__name__)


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
            resume_budget_paused_campaigns(rule)
            preview = run_autobidder_rule(rule, dry_run=True)
            entity_changes = [
                {
                    "entity_id": item.get("article_id"),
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
            applied = result.get("status") == "sent"
            for item in result.get("decisions", []):
                item_applied = applied and item.get("actionable") is not False
                record_automation_run(
                    policy,
                    actor=rule.user,
                    entity_id=item.get("article_id"),
                    before={
                        "bid": item.get("old_bid"),
                        "campaign_id": item.get("campaign_id"),
                        "placement": item.get("placement"),
                    },
                    after={
                        "bid": item.get("new_bid"),
                        "campaign_id": item.get("campaign_id"),
                        "placement": item.get("placement"),
                    },
                    reason=item.get("decision", "scheduled autobidder"),
                    status="blocked" if item.get("actionable") is False else "applied" if item_applied else "error",
                    can_rollback=item_applied,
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
            policy=run.policy,
            entity_id=run.entity_id,
            status="applied",
            created_at__gt=run.created_at,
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
        decision = {
            "article_id": run.entity_id,
            "campaign_id": campaign_id,
            "old_bid": run.after.get("bid") or 0,
            "new_bid": run.before.get("bid") or 0,
            "placement": run.before.get("placement") or rule.placement,
            "decision": f"rollback automation run {run.id}",
            "metrics": {"source": "automation_journal"},
        }
        if not decision["new_bid"]:
            return {"success": False, "error": "Предыдущее значение ставки отсутствует", "code": "state_missing"}
        if not is_demo_token(token):
            send_bid_updates(rule, [decision])

        AutoBidderLog.objects.create(
            user=token.user,
            token=token,
            rule=rule,
            campaign_id=campaign_id,
            article_id=run.entity_id,
            old_bid=decision["old_bid"],
            new_bid=decision["new_bid"],
            decision=decision["decision"],
            metrics=decision["metrics"],
            status="sent",
        )
        run.can_rollback = False
        run.save(update_fields=["can_rollback"])
        rollback = record_automation_run(
            run.policy,
            actor=actor,
            entity_id=run.entity_id,
            before=run.after,
            after=run.before,
            reason=f"Явный откат запуска {run.id}",
            status="rolled_back",
            request_id=request_id,
            rollback_of=run,
        )
        return json_safe({"success": True, "rollback_run_id": rollback.id, "source": "automation_journal"})
