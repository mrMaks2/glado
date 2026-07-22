from celery import shared_task
from django.contrib.auth import get_user_model
from django.db import transaction

from common.frontend_api import json_safe
from common.wb_api import get_user_wb_token, is_demo_token
from common.wb_dom_diagnostics import diagnose_wb_dom
from workspaces.automation import AutomationBlocked, ensure_automation_allowed, policy_for_token, record_automation_run
from workspaces.models import AutomationRun, Membership
from workspaces.services import ensure_token_role

from .models import RepricerLog, RepricerRule
from .services import (
    acquire_hourly_repricer_lock,
    hourly_reprice_active_tokens,
    process_enabled_repricer_rules,
    release_hourly_repricer_lock,
    latest_repricer_logs,
    decimal_number,
    fetch_wb_prices_api_rows,
    fetch_price_rows,
    resolve_cabinet_dom_seller_id,
    run_repricer_rule,
    serialize_repricer_rule,
    upload_reprice_task,
)


def _diagnostic_prices_fallback(token):
    if is_demo_token(token):
        return [], ""
    try:
        return fetch_wb_prices_api_rows(token, max_articles=20), ""
    except Exception as exc:
        return [], str(exc)


def _successful_refresh_token_ids(report):
    return [
        item["token_id"]
        for item in report.get("results") or []
        if item.get("token_id") is not None
        and not item.get("error")
        and not item.get("skipped")
        and int(item.get("rows") or 0) > 0
    ]


@shared_task
def run_wb_dom_diagnostic(actor_id, *, token_id=None, seller_id="", request_id=""):
    actor = get_user_model().objects.get(pk=actor_id)
    if not actor.is_superuser:
        raise PermissionError("WB DOM diagnostics are available only to superusers")

    seller_id = str(seller_id or "").strip()
    has_token = token_id not in (None, "")
    if has_token == bool(seller_id):
        raise ValueError("Specify exactly one WB token or seller ID")
    if seller_id and (not seller_id.isdigit() or len(seller_id) > 30):
        raise ValueError("Seller ID must contain no more than 30 digits")

    token = get_user_wb_token(actor, token_id) if has_token else None
    resolved_seller_id = resolve_cabinet_dom_seller_id(token) if token else seller_id
    if resolved_seller_id:
        report = diagnose_wb_dom(seller_id=resolved_seller_id)
    else:
        report = {
            "success": False,
            "parser_status": "failed",
            "error": "cabinet_seller_not_found",
            "dom_opened": False,
            "fallback_recommended": True,
            "rows_count": 0,
            "rows": [],
            "attempts": [],
            "duration_ms": 0,
        }
    report["cabinet"] = {
        "token_id": token.id if token else None,
        "name": token.token_name if token else f"ID кабинета {seller_id}",
        "seller_id": resolved_seller_id,
    }
    if token and not report.get("success"):
        fallback_rows, fallback_error = _diagnostic_prices_fallback(token)
        if fallback_rows:
            report.update(
                {
                    "success": True,
                    "parser_status": "fallback",
                    "dom_error": report.get("error", ""),
                    "fallback_used": True,
                    "fallback_source": "WB Prices API",
                    "fallback_recommended": False,
                    "rows_count": len(fallback_rows),
                    "rows": fallback_rows[:20],
                }
            )
        elif fallback_error:
            report["fallback_error"] = fallback_error[:2000]
    elif not token and not report.get("success"):
        report["fallback_recommended"] = False
    return json_safe(
        {
            **report,
            "request_id": request_id,
        }
    )


@shared_task
def retry_deferred_wb_dom(token_ids, rule_token_ids=None):
    price_refresh = hourly_reprice_active_tokens(token_ids=token_ids)
    refreshed_ids = set(_successful_refresh_token_ids(price_refresh))
    pending_rule_ids = [token_id for token_id in (rule_token_ids or []) if token_id in refreshed_ids]
    rules = process_enabled_repricer_rules(token_ids=pending_rule_ids) if pending_rule_ids else []
    return {"price_refresh": price_refresh, "repricer_rules": rules}


@shared_task
def run_hourly_repricer():
    lock_id = acquire_hourly_repricer_lock()
    if not lock_id:
        return {"skipped": "already_running"}

    try:
        price_refresh = hourly_reprice_active_tokens()
        refreshed_token_ids = _successful_refresh_token_ids(price_refresh)
        rules = process_enabled_repricer_rules(token_ids=refreshed_token_ids)
        deferred_token_ids = price_refresh.get("deferred_token_ids") or []
        if deferred_token_ids:
            refreshed_set = set(refreshed_token_ids)
            pending_rule_ids = [token_id for token_id in deferred_token_ids if token_id not in refreshed_set]
            retry_deferred_wb_dom.apply_async(args=[deferred_token_ids, pending_rule_ids])
        return {"price_refresh": price_refresh, "repricer_rules": rules}
    finally:
        release_hourly_repricer_lock(lock_id)


@shared_task
def execute_repricer_run(rule_id, actor_id, *, dry_run=True, confirmed=False, request_id=""):
    actor = get_user_model().objects.get(pk=actor_id)
    rule = RepricerRule.objects.select_related("user", "token").get(pk=rule_id)
    ensure_token_role(actor, rule.token, "repricer")
    policy = policy_for_token(rule.token, "repricer", actor=actor)
    try:
        preview = run_repricer_rule(rule, dry_run=True)
        entity_changes = [
            {
                "entity_id": item.get("article_id"),
                "percent": abs(item["new_price"] - item["old_price"]) / item["old_price"] * 100,
            }
            for item in preview.get("decisions", [])
            if item.get("old_price")
        ]
        ensure_automation_allowed(
            policy,
            dry_run=dry_run,
            confirmed=confirmed,
            change_percent=max((item["percent"] for item in entity_changes), default=0),
            entity_changes=entity_changes,
            target_values=[item.get("new_price") for item in preview.get("decisions", [])],
        )
        result = preview if dry_run else run_repricer_rule(rule, dry_run=False, prepared=preview)
        applied = not dry_run and result.get("status") == "sent"
        for item in result.get("decisions", []):
            record_automation_run(
                policy,
                actor=actor,
                entity_id=item.get("article_id"),
                before={
                    "price": item.get("old_price"),
                    "base_price": item.get("old_base_price"),
                    "discount": item.get("discount"),
                },
                after={
                    "price": item.get("new_price"),
                    "base_price": item.get("new_base_price"),
                    "discount": item.get("discount"),
                },
                reason=item.get("decision", ""),
                status="preview" if dry_run else "applied" if applied else "error",
                request_id=request_id,
                can_rollback=applied,
            )
        return json_safe(
            {
                "success": True,
                **result,
                "rule": serialize_repricer_rule(rule),
                "logs": latest_repricer_logs(actor),
            }
        )
    except AutomationBlocked as exc:
        record_automation_run(
            policy,
            actor=actor,
            reason=str(exc),
            status="confirmation_required" if exc.code == "confirmation_required" else "blocked",
            request_id=request_id,
        )
        return {"success": False, "error": str(exc), "code": exc.code}


@shared_task
def execute_repricer_rollback(run_id, actor_id, *, request_id=""):
    actor = get_user_model().objects.get(pk=actor_id)
    with transaction.atomic():
        run = (
            AutomationRun.objects.select_for_update()
            .select_related("policy__cabinet__token")
            .get(pk=run_id, policy__automation_type="repricer")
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

        token = run.policy.cabinet.token
        rule = RepricerRule.objects.filter(user=token.user, token=token).order_by("id").first()
        if not rule:
            return {"success": False, "error": "Правило репрайсера не найдено", "code": "not_found"}

        expected_price = decimal_number(run.after.get("price"))
        source = "demo"
        if is_demo_token(token):
            current_price = expected_price
        else:
            rows, source, _ = fetch_price_rows(token.user, token, {"article_ids": [run.entity_id]})
            current = next((item for item in rows if str(item.get("article")) == run.entity_id), None)
            if not current:
                return {"success": False, "error": "Текущая цена не найдена в DOM WB", "code": "current_state_missing"}
            current_price = decimal_number(current.get("discounted_price") or current.get("price"))

        if abs(current_price - expected_price) > decimal_number("0.01"):
            return {
                "success": False,
                "error": "Цена уже изменилась после этого запуска; автоматический откат отменён",
                "code": "state_changed",
            }

        decision = {
            "article_id": run.entity_id,
            "old_price": current_price,
            "new_price": decimal_number(run.before.get("price")),
            "old_base_price": decimal_number(run.after.get("base_price")),
            "new_base_price": decimal_number(run.before.get("base_price")),
            "discount": decimal_number(run.before.get("discount")),
            "decision": f"rollback automation run {run.id}",
            "metrics": {"source": source},
            "status": "sent",
        }
        if not is_demo_token(token):
            upload_reprice_task(rule, [decision])

        RepricerLog.objects.create(
            user=token.user,
            token=token,
            rule=rule,
            article_id=run.entity_id,
            old_price=decision["old_price"],
            new_price=decision["new_price"],
            old_base_price=decision["old_base_price"],
            new_base_price=decision["new_base_price"],
            discount=decision["discount"],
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
            can_rollback=False,
            rollback_of=run,
        )
        return json_safe({"success": True, "rollback_run_id": rollback.id, "source": source})
