import requests

from celery import shared_task
from django.contrib.auth import get_user_model
from django.db import transaction

from catalog.services import normalized_article_ids
from common.frontend_api import json_safe
from common.wb_api import get_accessible_wb_tokens, is_demo_token
from common.wb_dom_parser import DEFAULT_USER_AGENT, compatible_user_agent, diagnose_wb_dom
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
    run_repricer_rule,
    serialize_repricer_rule,
    upload_reprice_task,
)


def _diagnostic_prices_fallback(actor, article_ids):
    requested = list(dict.fromkeys(str(article).strip() for article in article_ids or [] if str(article).strip()))
    if not requested:
        return [], ""

    requested_set = set(requested)
    candidates = []
    for token in get_accessible_wb_tokens(actor).select_related("cabinet"):
        if is_demo_token(token):
            continue
        known = set(normalized_article_ids(token))
        overlap = len(requested_set.intersection(known))
        if overlap:
            candidates.append((overlap, token))

    last_error = ""
    for _, token in sorted(candidates, key=lambda item: item[0], reverse=True):
        try:
            rows = fetch_wb_prices_api_rows(token, requested, max_articles=len(requested))
        except Exception as exc:
            last_error = str(exc)
            continue
        if rows:
            return rows, ""
    return [], last_error


def _minor_price(value):
    try:
        return round(float(value) / 100, 2) if value is not None else None
    except (TypeError, ValueError):
        return None


def _diagnostic_public_card_fallback(article_ids):
    requested = list(dict.fromkeys(str(article).strip() for article in article_ids or [] if str(article).strip()))
    if not requested:
        return [], ""
    try:
        response = requests.get(
            "https://card.wb.ru/cards/v4/detail",
            params={
                "appType": 1,
                "curr": "rub",
                "dest": -1257786,
                "spp": 30,
                "lang": "ru",
                "nm": ";".join(requested),
            },
            headers={"User-Agent": compatible_user_agent(DEFAULT_USER_AGENT)},
            timeout=15,
        )
        response.raise_for_status()
        products = response.json().get("products") or []
    except (requests.RequestException, ValueError, AttributeError) as exc:
        return [], str(exc)

    rows = []
    for product in products:
        article = str(product.get("id") or "").strip()
        if article not in requested:
            continue
        old_price = None
        discounted_price = None
        for size in product.get("sizes") or []:
            price = size.get("price") or {}
            if not isinstance(price, dict):
                continue
            old_price = _minor_price(price.get("basic"))
            discounted_price = _minor_price(price.get("product") or price.get("wallet") or price.get("total"))
            if old_price is not None or discounted_price is not None:
                break
        if old_price is None:
            old_price = _minor_price(product.get("priceU"))
        if discounted_price is None:
            discounted_price = _minor_price(product.get("salePriceU"))
        if old_price is None:
            old_price = discounted_price
        if discounted_price is None:
            discounted_price = old_price
        discount = 0
        if old_price and discounted_price is not None:
            discount = max(0, round((old_price - discounted_price) / old_price * 100))
        rows.append(
            {
                "article": article,
                "product_name": product.get("name") or "",
                "price": old_price,
                "discount": discount,
                "discounted_price": discounted_price,
                "status": "WB Card API",
                "source": "WB Card API",
                "available": bool(product.get("totalQuantity")),
            }
        )
    return rows, ""


@shared_task
def run_wb_dom_diagnostic(actor_id, *, seller_id="", article_ids=None, request_id=""):
    actor = get_user_model().objects.get(pk=actor_id)
    if not actor.is_superuser:
        raise PermissionError("WB DOM diagnostics are available only to superusers")
    requested_articles = article_ids or []
    report = diagnose_wb_dom(
        seller_id=seller_id,
        article_ids=requested_articles,
    )
    if not report.get("success"):
        fallback_rows, fallback_error = _diagnostic_prices_fallback(actor, requested_articles)
        fallback_source = "WB Prices API"
        if not fallback_rows:
            public_rows, public_error = _diagnostic_public_card_fallback(requested_articles)
            if public_rows:
                fallback_rows = public_rows
                fallback_source = "WB Card API"
            elif public_error:
                fallback_error = "; ".join(value for value in (fallback_error, public_error) if value)
        if fallback_rows:
            report.update(
                {
                    "success": True,
                    "parser_status": "fallback",
                    "dom_error": report.get("error", ""),
                    "fallback_used": True,
                    "fallback_source": fallback_source,
                    "fallback_recommended": False,
                    "rows_count": len(fallback_rows),
                    "rows": fallback_rows[:20],
                }
            )
        elif fallback_error:
            report["fallback_error"] = fallback_error[:2000]
    return json_safe(
        {
            **report,
            "request_id": request_id,
        }
    )


@shared_task
def run_hourly_repricer():
    lock_id = acquire_hourly_repricer_lock()
    if not lock_id:
        return {"skipped": "already_running"}

    try:
        price_refresh = hourly_reprice_active_tokens()
        rules = process_enabled_repricer_rules()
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
