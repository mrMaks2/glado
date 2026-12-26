from uuid import uuid4

from common.wb_transport import wb_operation, wb_access
from celery import shared_task
from django.core.cache import cache
from django.core.exceptions import ValidationError
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.usage import usage_summary
from workspaces.access import workspace_billing_user
from common.frontend_api import json_safe
from common.wb_api import WBAPIError, get_user_wb_token, is_demo_token
from common.wb_dom_diagnostics import diagnose_wb_dom
from common.wb_transport import MANUAL_STOREFRONT_QUEUE, manual_storefront_enabled, seller_page_url
from workspaces.automation import AutomationBlocked, ensure_automation_allowed, policy_for_token, record_automation_run
from workspaces.models import AutomationRun, Membership
from workspaces.services import ensure_token_role

from . import market
from .models import RepricerLog, RepricerRule, RepricerUpload
from .services import (
    acquire_hourly_repricer_lock,
    hourly_reprice_active_tokens,
    process_enabled_repricer_rules,
    release_hourly_repricer_lock,
    latest_repricer_logs,
    decimal_number,
    fetch_wb_prices_api_rows,
    resolve_cabinet_dom_seller_id,
    run_repricer_rule,
    serialize_repricer_rule,
    upload_reprice_task,
    verify_reprice_upload,
)


@shared_task(bind=True, max_retries=8)
def reconcile_repricer_upload(self, upload_id):
    upload = RepricerUpload.objects.select_related("token", "rule").get(pk=upload_id)
    if upload.status in {"applied", "failed", "partial", "quarantine"}:
        return {"upload_id": upload.id, "status": upload.status, "complete": True}

    report = verify_reprice_upload(upload)
    upload.attempts += 1
    upload.response = {**(upload.response or {}), "verification": report}
    upload.error = str(report.get("error") or "")[:4000]
    if not report.get("complete") and upload.attempts <= self.max_retries:
        upload.status = "processing"
        upload.save(update_fields=["attempts", "status", "response", "error", "updated_at"])
        delay = report.get("retry_after") or min(300, 15 * (2 ** min(upload.attempts - 1, 4)))
        raise self.retry(countdown=delay)

    verified = set(str(value) for value in (report.get("verified") or []))
    quarantined = {
        str(item.get("article_id")) for item in (report.get("quarantined") or [])
    }
    rejected = {str(item.get("article_id")) for item in (report.get("rejected") or [])}
    expected = {
        str(item.get("article_id")) for item in (upload.decisions or []) if item.get("article_id")
    }
    unresolved = expected - verified - quarantined - rejected
    if unresolved and not report.get("complete"):
        # Keep the existing write lock. Exhausting retries is not a WB rejection.
        upload.status = "processing"
        upload.error = "Нет итогового ответа WB. Сверьте цену в кабинете перед повторной отправкой."
    elif quarantined:
        upload.status = "quarantine"
    elif verified == expected:
        upload.status = "applied"
    elif verified:
        upload.status = "partial"
    else:
        upload.status = "failed"
    upload.completed_at = None if upload.status == "processing" else timezone.now()
    upload.save(
        update_fields=["attempts", "status", "response", "error", "completed_at", "updated_at"]
    )

    logs = RepricerLog.objects.filter(upload=upload)
    logs.filter(article_id__in=verified).update(status="applied", error="")
    logs.filter(article_id__in=quarantined).update(
        status="quarantine", error="WB поместил изменение цены в карантин"
    )
    logs.filter(article_id__in=rejected).update(status="rejected", error="WB отклонил изменение цены")
    logs.filter(article_id__in=unresolved).update(
        status="processing", error="Нет подтверждения WB. Сверьте фактическую цену в кабинете."
    )
    from unit_economics.execution_locks import release_verified
    release_verified(upload.token, verified | rejected, "repricer", upload_id=upload.id)

    for run in AutomationRun.objects.filter(pk__in=upload.automation_run_ids or []):
        if run.entity_id in verified:
            if run.rollback_of_id:
                run.status = "rolled_back"
                run.can_rollback = False
            else:
                run.status = "applied"
                run.can_rollback = True
        else:
            run.status = "error"
            run.can_rollback = False
            if run.entity_id in quarantined:
                run.reason = f"{run.reason}\nWB поместил цену в карантин".strip()
            elif run.entity_id in rejected:
                run.reason = f"{run.reason}\nWB отклонил изменение цены".strip()
            else:
                run.reason = f"{run.reason}\nWB не подтвердил применение цены".strip()
        run.save(update_fields=["status", "can_rollback", "reason"])

    return {
        "upload_id": upload.id,
        "wb_upload_id": upload.external_id,
        "status": upload.status,
        "verified": sorted(verified),
        "unresolved": sorted(unresolved),
        "rejected": sorted(rejected),
        "quarantined": sorted(quarantined),
        "complete": upload.status != "processing",
    }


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
def run_wb_dom_diagnostic(actor_id, *, token_id=None, seller_id="", request_id="", public_url=None):
    actor = get_user_model().objects.get(pk=actor_id)
    if not actor.is_superuser:
        raise PermissionError("WB DOM diagnostics are available only to superusers")

    seller_id = str(seller_id or "").strip()
    has_token = token_id not in (None, "")
    if has_token == bool(seller_id):
        raise ValueError("Specify exactly one WB token or seller ID")
    target = seller_page_url(seller_id) if seller_id else None
    options = {}
    if public_url is not None:
        delivery = run_wb_dom_diagnostic.request.delivery_info or {}
        if (has_token or not manual_storefront_enabled() or public_url != target
                or delivery.get("routing_key") != MANUAL_STOREFRONT_QUEUE):
            raise ValueError("Недопустимый маршрут публичной проверки WB")
        options["public_url"] = target

    token = get_user_wb_token(actor, token_id) if has_token else None
    resolved_seller_id = resolve_cabinet_dom_seller_id(token) if token else seller_id
    if resolved_seller_id:
        report = diagnose_wb_dom(seller_id=resolved_seller_id, billing_actor=actor, **options)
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
def execute_repricer_run(rule_id, actor_id, *, dry_run=True, confirmed=False, request_id="", preview_id="", draft=None):
    if not dry_run and not wb_access(effect="price"):
        return {"success": False, "error": "Изменение цены отключено", "code": "write_disabled"}
    actor = get_user_model().objects.get(pk=actor_id)
    rule = RepricerRule.objects.select_related("user", "token").get(pk=rule_id)
    ensure_token_role(actor, rule.token, "repricer")
    policy = policy_for_token(rule.token, "repricer", actor=actor)
    try:
        if draft is not None:
            if not dry_run or not isinstance(draft, dict):
                raise ValidationError("Черновик доступен только для проверки")
            from .services import update_repricer_rule
            temporary = update_repricer_rule(rule, draft, persist=False)
            ensure_automation_allowed(policy, dry_run=True)
            return json_safe({"success": True, **run_repricer_rule(temporary,dry_run=True),
                              "remaining": (usage_summary(workspace_billing_user(actor)) or {}).get("remaining")})
        use_market = rule.article_rules.filter(is_enabled=True, strategy__in=market.STRATEGIES).exists()
        prefix = f"repricer:confirmed-preview:{actor.pk}:{rule.pk}:"
        if not dry_run and (use_market or preview_id):
            if not confirmed or not preview_id:
                raise ValidationError("Сначала проверьте расчёт и подтвердите изменение цен.")
            saved = cache.get(prefix + preview_id)
            if not saved or saved["version"] != rule.updated_at.isoformat():
                raise ValidationError("Расчёт устарел или настройки изменились. Обновите предпросмотр.")
            preview = saved["preview"]
        else:
            preview = run_repricer_rule(rule, dry_run=True)
        entity_changes = [
            {
                "entity_id": item.get("article_id"),
                "percent": abs(item["new_price"] - item["old_price"]) / item["old_price"] * 100,
            }
            for item in preview.get("decisions", [])
            if item.get("old_price") and item.get("status") != "skipped"
        ]
        ensure_automation_allowed(
            policy,
            dry_run=dry_run,
            confirmed=confirmed,
            change_percent=max((item["percent"] for item in entity_changes), default=0),
            entity_changes=entity_changes,
            target_values=[
                item.get("new_price")
                for item in preview.get("decisions", [])
                if item.get("status") != "skipped"
            ],
        )
        if not dry_run and preview_id:
            if not cache.add(prefix + preview_id + ":used", True, timeout=600):
                raise ValidationError("Этот расчёт уже был отправлен. Обновите предпросмотр.")
            cache.delete(prefix + preview_id)
        result = preview if dry_run else run_repricer_rule(rule, dry_run=False, prepared=preview)
        if dry_run and use_market and result["status"] == "preview":
            key = uuid4().hex
            cache.set(prefix + key, {"version": rule.updated_at.isoformat(), "preview": result}, timeout=600)
            result = {**result, "preview_id": key}
        confirmed = not dry_run and result.get("status") == "applied"
        pending = not dry_run and result.get("status") == "processing"
        automation_run_ids = []
        for item in result.get("decisions", []):
            skipped = item.get("status") == "skipped"
            run = record_automation_run(
                policy,
                actor=actor,
                entity_id=item.get("article_id"),
                before={
                    "price": item.get("old_price"),
                    "base_price": item.get("old_base_price"),
                    "discount": item.get("old_discount", item.get("discount")),
                },
                after={
                    "price": item.get("new_price"),
                    "base_price": item.get("new_base_price"),
                    "discount": item.get("discount"),
                },
                reason=item.get("decision", ""),
                status=(
                    "preview"
                    if dry_run
                    else "blocked"
                    if skipped
                    else "pending"
                    if pending
                    else "applied"
                    if confirmed
                    else "error"
                ),
                request_id=request_id,
                can_rollback=confirmed and not skipped,
            )
            if pending and not skipped:
                automation_run_ids.append(run.id)
        if result.get("upload_id"):
            upload = RepricerUpload.objects.get(pk=result["upload_id"])
            upload.automation_run_ids = automation_run_ids
            upload.save(update_fields=["automation_run_ids", "updated_at"])
            reconcile_repricer_upload.apply_async(args=[upload.id], countdown=15, queue="automation")
        return json_safe(
            {
                "success": True,
                **result,
                "rule": serialize_repricer_rule(rule),
                "logs": latest_repricer_logs(actor, token=rule.token),
                "remaining": (usage_summary(workspace_billing_user(actor)) or {}).get("remaining"),
            }
        )
    except ValidationError as exc:
        return {"success": False, "error": " ".join(exc.messages), "code": "invalid_preview"}
    except WBAPIError:
        return {"success": False, "error": "Не удалось получить свежие цены продавца. Проверьте доступ и лимит WB.", "code": "price_unavailable"}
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
@wb_operation("price_rollback")
def execute_repricer_rollback(run_id, actor_id, *, request_id=""):
    if not wb_access(effect="price_rollback"):
        return {"success": False, "error": "Откат цены отключён", "code": "write_disabled"}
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
            role__in=("owner", "admin", "price_manager"),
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
                "error": "Цена уже изменялась после этого запуска; откат отменён",
                "code": "state_changed",
            }

        token = run.policy.cabinet.token
        rule = RepricerRule.objects.filter(user=token.user, token=token).order_by("id").first()
        if not rule:
            return {"success": False, "error": "Правило репрайсера не найдено", "code": "not_found"}
        run.can_rollback = False
        run.save(update_fields=["can_rollback"])
        snapshot = {
            "run": run,
            "token": token,
            "rule": rule,
            "expected_base": decimal_number(run.after.get("base_price")),
            "expected_discount": decimal_number(run.after.get("discount")),
        }

    try:
        if is_demo_token(snapshot["token"]):
            current_base = snapshot["expected_base"]
            current_price = decimal_number(snapshot["run"].after.get("price"))
            source = "demo"
        else:
            rows = fetch_wb_prices_api_rows(snapshot["token"], [snapshot["run"].entity_id])
            current = next(
                (item for item in rows if str(item.get("article")) == snapshot["run"].entity_id),
                None,
            )
            if not current:
                raise ValueError("Текущая цена продавца не найдена в Prices API")
            current_base = decimal_number(current.get("seller_base_price") or current.get("price"))
            current_price = decimal_number(
                current.get("seller_discounted_price") or current.get("discounted_price") or current_base
            )
            current_discount = decimal_number(
                current.get("seller_discount") if current.get("seller_discount") is not None else current.get("discount")
            )
            if (
                abs(current_base - snapshot["expected_base"]) > Decimal("1")
                or abs(current_discount - snapshot["expected_discount"]) > Decimal("1")
            ):
                raise RuntimeError("Цена уже изменена в WB вручную или другим сервисом")
            source = "WB Prices API"

        decision = {
            "article_id": snapshot["run"].entity_id,
            "old_price": current_price,
            "new_price": decimal_number(snapshot["run"].before.get("price")),
            "old_base_price": current_base,
            "new_base_price": decimal_number(snapshot["run"].before.get("base_price")),
            "discount": decimal_number(snapshot["run"].before.get("discount")),
            "decision": f"rollback automation run {snapshot['run'].id}",
            "metrics": {"source": source},
            "status": "processing",
        }
        upload = None
        if not is_demo_token(snapshot["token"]):
            upload_result = upload_reprice_task(snapshot["rule"], [decision])
            upload = upload_result.get("upload")
            if not upload:
                raise RuntimeError("WB не принял задание отката")

        RepricerLog.objects.create(
            user=snapshot["token"].user,
            token=snapshot["token"],
            rule=snapshot["rule"],
            upload=upload,
            article_id=snapshot["run"].entity_id,
            old_price=decision["old_price"],
            new_price=decision["new_price"],
            old_base_price=decision["old_base_price"],
            new_base_price=decision["new_base_price"],
            discount=decision["discount"],
            decision=decision["decision"],
            metrics=decision["metrics"],
            status="processing" if upload else "applied",
        )
        run.can_rollback = False
        rollback = record_automation_run(
            snapshot["run"].policy,
            actor=actor,
            entity_id=snapshot["run"].entity_id,
            before=snapshot["run"].after,
            after=snapshot["run"].before,
            reason=f"Явный откат запуска {snapshot['run'].id}",
            status="pending" if upload else "rolled_back",
            request_id=request_id,
            can_rollback=False,
            rollback_of=snapshot["run"],
        )
        if upload:
            upload.automation_run_ids = [rollback.id]
            upload.save(update_fields=["automation_run_ids", "updated_at"])
            reconcile_repricer_upload.apply_async(args=[upload.id], countdown=15, queue="automation")
        return json_safe(
            {
                "success": True,
                "rollback_run_id": rollback.id,
                "source": source,
                "status": "processing" if upload else "rolled_back",
            }
        )
    except Exception as exc:
        AutomationRun.objects.filter(pk=snapshot["run"].pk, status="applied").update(can_rollback=True)
        return {"success": False, "error": str(exc), "code": "state_changed"}
