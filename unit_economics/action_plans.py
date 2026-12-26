"""Persisted sequential execution. A response to a write is not its confirmation."""

import hashlib
from common.wb_transport import wb_operation, require_effect
import json
from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from catalog.models import ProductSnapshot
from catalog.services import normalized_article_ids
from common.frontend_api import json_safe
from common.wb_api import is_demo_token
from leftovers.models import PurchaseOrder
from price_tools.models import RepricerArticleRule, RepricerRule, RepricerUpload
from price_tools.services import fetch_wb_prices_api_rows, run_repricer_rule
from price_tools.services import verify_reprice_upload
from promotion_tools.models import AutoBidderRule
from promotion_tools.services import (
    fetch_campaign_states,
    fetch_daily_spend,
    run_autobidder_rule,
)
from statistics_app.models import Statics
from workspaces.automation import (
    AutomationBlocked,
    ensure_automation_allowed,
    policy_for_token,
    record_automation_run,
)
from workspaces.models import AuditEvent, AutomationPolicy, AutomationRun
from workspaces.services import ensure_token_role
from .execution_locks import owned_execution, release, reserve
from .models import CommercialActionPlan, ProductCost, ProductStrategy
from .strategies import CommercialGuard
from .calculations import unit_profit
from .services import CostResolver


def plan_data(plan):
    return json_safe(
        {
            "id": plan.id,
            "article": plan.article_number,
            "status": plan.status,
            "revision": plan.revision,
            "snapshot": plan.snapshot,
            "data_version": plan.data_version,
            "steps": plan.steps,
            "error": plan.error,
            "created_at": plan.created_at,
            "confirmed_at": plan.confirmed_at,
        }
    )


def _rule_values(rule):
    return {
        field.name: getattr(rule, field.attname)
        for field in rule._meta.fields
        if not field.name.startswith("last_")
        and field.name
        not in (
            "created_at",
            "updated_at",
            "budget_paused_on",
            "budget_paused_campaign_ids",
        )
    }


def source_snapshot(token, article, steps):
    now = timezone.now()
    snapshot = (
        ProductSnapshot.objects.filter(
            cabinet_product__cabinet__token=token,
            cabinet_product__product__external_id=article,
            data_quality="actual",
            stock__isnull=False,
            captured_at__lte=now,
        )
        .order_by("-captured_at")
        .values("id", "captured_at", "stock", "price", "sale_price", "ad_spend")
        .first()
    )
    rules = []
    for step in steps:
        model = RepricerRule if step["kind"] == "repricer" else AutoBidderRule
        rule = model.objects.get(pk=step["rule_id"], token=token)
        rules.append({"kind": step["kind"], "rule": _rule_values(rule)})
    result = {
        "stock": snapshot,
        "date": timezone.localdate(),
        "costs": list(
            ProductCost.objects.filter(article_number=article)
            .filter(Q(token=token) | Q(token__isnull=True, user_id=token.user_id))
            .order_by("id")
            .values()
        ),
        "strategy": list(
            ProductStrategy.objects.filter(token=token, article_number=article).values()
        ),
        "statistics": list(
            Statics.objects.filter(
                token=token,
                article_number_WB=article,
                date__gte=timezone.localdate() - timedelta(days=30),
            )
            .order_by("date", "id")
            .values(
                "id",
                "date",
                "total_num_orders",
                "total_sum_orders",
                "buyouts_sum",
                "buyouts_num",
                "adv_expenses",
            )
        ),
        "rules": rules,
        "article_rules": list(
            RepricerArticleRule.objects.filter(
                rule_id__in=[
                    step["rule_id"] for step in steps if step["kind"] == "repricer"
                ],
                article_id=article,
            ).values()
        ),
        "supply_orders": [
            {
                "id": order.id,
                "revision": order.revision,
                "expected_on": order.expected_on,
                "lines": order.lines,
            }
            for order in PurchaseOrder.objects.filter(
                token=token, status="placed"
            ).order_by("id")
            if any(line["article"] == article for line in order.lines)
        ],
        "policies": list(
            AutomationPolicy.objects.filter(
                cabinet__token=token,
                automation_type__in=[step["kind"] for step in steps],
            )
            .order_by("id")
            .values()
        ),
        "joint_economics": validate_joint_actions(token, article, steps),
    }
    return json_safe(result)


def fingerprint(snapshot):
    return hashlib.sha256(
        json.dumps(
            snapshot,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode()
    ).hexdigest()


def validate_joint_actions(token, article, steps):
    growing_demand = any(
        Decimal(str(item["new_price"])) < Decimal(str(item["old_price"]))
        if step["kind"] == "repricer" else Decimal(str(item["new_bid"])) > Decimal(str(item["old_bid"]))
        for step in steps for item in step["prepared"]["decisions"]
    )
    if growing_demand:
        stock = ProductSnapshot.objects.filter(
            cabinet_product__cabinet__token=token, cabinet_product__product__external_id=article,
            data_quality="actual", stock__isnull=False,
            captured_at__range=(timezone.now() - timedelta(hours=48), timezone.now()),
        ).order_by("-captured_at").first()
        if stock is None or stock.stock <= 0:
            raise ValidationError("Рост рекламы или снижение цены требуют подтверждённого положительного остатка не старше 48 часов.")
    price_step = next((step for step in steps if step["kind"] == "repricer"), None)
    ad_step = next((step for step in steps if step["kind"] == "autobidder"), None)
    if (
        not price_step
        or not ad_step
        or not any(
            Decimal(str(item["new_bid"])) > Decimal(str(item["old_bid"]))
            for item in ad_step["prepared"]["decisions"]
        )
    ):
        return {"basis": "no_joint_bid_growth"}
    price = min(
        Decimal(str(item["new_price"])) for item in price_step["prepared"]["decisions"]
    )
    cost = CostResolver([token]).get(token.id, article, timezone.localdate())
    stats = list(
        Statics.objects.filter(
            token=token,
            article_number_WB=article,
            date__range=(
                timezone.localdate() - timedelta(days=14),
                timezone.localdate() - timedelta(days=1),
            ),
        )
    )
    if (
        not cost
        or len(stats) != 14
        or len({row.date for row in stats}) != 14
        or any(row.buyouts_num is None or row.adv_expenses is None for row in stats)
    ):
        raise ValidationError(
            "Для общего плана с ростом ставки заполните расходы и загрузите 14 полных дней выкупов и рекламы."
        )
    units = sum(row.buyouts_num for row in stats)
    policy = ProductStrategy.objects.filter(
        token=token, article_number=article, is_enabled=True
    ).first()
    minimum = policy.minimum_profit if policy else Decimal(0)
    allowance = (
        max(
            Decimal(0),
            unit_profit(
                price,
                cost.direct_unit_cost + cost.wb_unit_cost,
                cost.tax_rate,
                cost.wb_commission_rate,
            )
            - minimum,
        )
        * Decimal(units)
        / 14
    )
    rule = AutoBidderRule.objects.get(pk=ad_step["rule_id"], token=token)
    if units <= 0 or rule.daily_budget <= 0 or rule.daily_budget > allowance:
        raise ValidationError(
            "Дневной рекламный лимит превышает запас прибыли при новой цене. Уменьшите бюджет или измените цену."
        )
    return json_safe(
        {
            "basis": "scenario_at_planned_price_and_last_14_day_buyouts",
            "planned_price": price,
            "buyouts_per_day": Decimal(units) / 14,
            "minimum_profit": minimum,
            "maximum_daily_ad_spend": allowance,
            "configured_daily_ad_budget": rule.daily_budget,
        }
    )


def prepare_plan(token, actor, article, order=None):
    if str(article) not in set(normalized_article_ids(token)):
        raise ValidationError("Выберите товар из кабинета.")
    steps = []
    for kind, model, runner in (
        ("repricer", RepricerRule, run_repricer_rule),
        ("autobidder", AutoBidderRule, run_autobidder_rule),
    ):
        ensure_token_role(actor, token, kind)
        rule = model.objects.filter(token=token, is_enabled=True).order_by("id").first()
        if rule is None:
            continue
        preview = runner(rule, dry_run=True)
        decisions = [
            item
            for item in preview.get("decisions", [])
            if str(item.get("article_id")) == str(article)
            and item.get("status") != "skipped"
            and item.get("actionable") is not False
        ]
        if decisions:
            policy_for_token(token, kind, actor=actor)
            steps.append(
                {
                    "kind": kind,
                    "rule_id": rule.id,
                    "status": "pending",
                    "prepared": json_safe({**preview, "decisions": decisions}),
                    "result": {},
                    "attempts": 0,
                }
            )
    if not steps:
        raise ValidationError(
            "Нет допустимых действий. Включите и настройте правила цены или рекламы для товара."
        )
    validate_joint_actions(token, str(article), steps)
    if order:
        if (
            not isinstance(order, list)
            or set(order) != {step["kind"] for step in steps}
            or len(order) != len(steps)
        ):
            raise ValidationError("Укажите каждое действие ровно один раз.")
        steps.sort(key=lambda step: order.index(step["kind"]))
    else:
        # Reducing advertising precedes a price cut; a price rise precedes bid growth.
        steps.sort(
            key=lambda step: 0
            if step["kind"] == "autobidder"
            and all(
                Decimal(str(item["new_bid"])) <= Decimal(str(item["old_bid"]))
                for item in step["prepared"]["decisions"]
            )
            else 1
            if step["kind"] == "repricer"
            else 2
        )
    snapshot = source_snapshot(token, str(article), steps)
    return CommercialActionPlan.objects.create(
        token=token,
        article_number=str(article),
        actor=actor,
        snapshot=snapshot,
        data_version=fingerprint(snapshot),
        steps=steps,
    )


def observed_decisions(plan, step):
    decisions = step["prepared"]["decisions"]
    if is_demo_token(plan.token):
        return [True] * len(decisions), [False] * len(decisions)
    if step["kind"] == "repricer":
        rows = {
            str(row["article"]): row
            for row in fetch_wb_prices_api_rows(
                plan.token, [plan.article_number], fresh=True
            )
        }

        def matches(item, direction):
            actual = rows.get(str(item["article_id"]))
            return bool(
                actual
                and actual.get("seller_price_verified")
                and Decimal(str(actual.get("seller_base_price")))
                == Decimal(str(item[f"{direction}_base_price"]))
                and Decimal(str(actual.get("seller_discount")))
                == Decimal(
                    str(
                        item.get(
                            "discount" if direction == "new" else "old_discount", 0
                        )
                    )
                )
            )
    else:
        rule = AutoBidderRule.objects.get(pk=step["rule_id"], token=plan.token)
        states = fetch_campaign_states(rule, fresh=True)

        def matches(item, direction):
            actual = (
                (states.get(str(item["campaign_id"])) or {}).get("bids") or {}
            ).get(str(item["article_id"]))
            return actual is not None and abs(
                Decimal(str(actual)) - Decimal(str(item[f"{direction}_bid"]))
            ) <= Decimal("0.01")

    return [matches(item, "new") for item in decisions], [
        matches(item, "old") for item in decisions
    ]


def assert_fresh(plan):
    current = source_snapshot(plan.token, plan.article_number, plan.steps)
    if fingerprint(current) != plan.data_version:
        raise AutomationBlocked(
            "Исходные данные изменились. Сохраните новый план; выполненные шаги останутся в истории.",
            code="plan_stale",
        )
    if timezone.now() - plan.created_at > timedelta(minutes=15):
        raise AutomationBlocked(
            "План старше 15 минут. Подготовьте новый расчёт.", code="plan_expired"
        )
    stock = current.get("stock")
    if (
        not stock
        or stock.get("stock") is None
        or timezone.now() - datetime.fromisoformat(stock["captured_at"])
        > timedelta(hours=48)
    ):
        raise AutomationBlocked(
            "Для исполнения нужен фактический остаток не старше 48 часов.",
            code="stock_stale",
        )


def _audit(plan, actor, action):
    AuditEvent.objects.create(
        workspace=plan.token.cabinet.workspace,
        actor=actor,
        action=action,
        entity_type="commercial_plan",
        entity_id=str(plan.id),
        after={"status": plan.status, "revision": plan.revision, "steps": plan.steps},
    )


@wb_operation("joint_plan")
def advance_plan(
    plan_id, actor, *, revision, confirmed=False, reconcile_only=False, cancel=False
):
    with transaction.atomic():
        plan = (
            CommercialActionPlan.objects.select_for_update()
            .select_related("token")
            .get(pk=plan_id)
        )
        for kind in {step["kind"] for step in plan.steps}:
            ensure_token_role(actor, plan.token, kind)
        if revision != plan.revision:
            raise ValidationError("План изменён. Обновите версию.")
        if plan.status in ("completed", "cancelled"):
            return plan
        if plan.status in ("executing", "reconciling") and (
            not reconcile_only
            or timezone.now() - plan.updated_at < timedelta(minutes=5)
        ):
            raise ValidationError(
                "Шаг уже отправляется. Сначала сверьте фактическое состояние WB."
            )
        if not confirmed and not reconcile_only:
            raise ValidationError("Подтвердите сохранённый план.")
        owner = f"plan:{plan.id}"
        reserve(plan.token, [plan.article_number], owner)
        step_index = next(
            (
                index
                for index, step in enumerate(plan.steps)
                if step["status"] != "applied"
            ),
            None,
        )
        if step_index is None:
            plan.status = "completed"
            release(owner)
            plan.save(update_fields=["status", "updated_at"])
            return plan
        step = plan.steps[step_index]
        checking = step["status"] in (
            "sending",
            "processing",
            "unknown",
            "partial",
            "unchanged",
        )
        if reconcile_only and not checking:
            raise ValidationError("В плане нет отправленного шага для сверки.")
        if cancel and checking:
            raise ValidationError("Сначала сверьте отправленный шаг с WB.")
        if cancel:
            plan.status, plan.error = (
                "cancelled",
                "Оставшиеся шаги отменены пользователем. Выполненные изменения сохранены.",
            )
            plan.revision += 1
            plan.save()
            release(owner)
            _audit(plan, actor, "commercial_plan_cancelled")
            return plan
        if step["attempts"] and not checking and not reconcile_only:
            raise ValidationError(
                "Этот шаг уже проходил исполнение. Отмените остаток и подготовьте новый план."
            )
        if checking or reconcile_only:
            # Reserve the plan state while the network read is outside the transaction.
            plan.status = "reconciling"
        else:
            require_effect("joint_plan")
            require_effect("price" if step["kind"] == "repricer" else "bid")
            assert_fresh(plan)
            plan.status = "executing"
            step["status"] = "sending"
            step["attempts"] += 1
            plan.confirmed_by, plan.confirmed_at = actor, timezone.now()
        plan.revision += 1
        plan.save()
        attempt_revision = plan.revision
    sending_started = False
    try:
        if checking or reconcile_only:
            applied, unchanged = observed_decisions(plan, step)
            rejected = False
            upload_id = step.get("result", {}).get("upload_id")
            if step["kind"] == "repricer" and upload_id and not all(applied):
                report = verify_reprice_upload(
                    RepricerUpload.objects.get(pk=upload_id, token=plan.token)
                )
                step["verification"] = json_safe(report)
                rejected = {
                    str(item["article_id"]) for item in report.get("rejected", [])
                } >= {str(item["article_id"]) for item in step["prepared"]["decisions"]}
            if all(applied):
                step["status"] = "applied"
                for run_id in step.get("run_ids") or []:
                    AutomationRun.objects.filter(pk=run_id).update(
                        status="applied", can_rollback=False
                    )
            elif rejected and all(unchanged):
                step["status"] = "blocked"
                plan.error = "WB отклонил шаг и показывает исходные значения. Можно отменить оставшиеся действия и подготовить новый план."
            elif all(unchanged):
                # Never automatically resend a possibly accepted operation.
                step["status"] = "unchanged"
                plan.error = "WB пока показывает исходные значения. Проверьте обработку запроса; повторная отправка автоматически запрещена."
            else:
                step["status"] = "partial"
                plan.error = "WB подтвердил часть изменений или другое значение. Блокировка сохранена; нужна сверка."
            plan.status = (
                "completed"
                if all(item["status"] == "applied" for item in plan.steps)
                else "ready"
                if step["status"] == "applied"
                else "blocked"
                if step["status"] == "blocked"
                and not any(item["status"] == "applied" for item in plan.steps)
                else "partial"
            )
        else:
            # Re-read both writers' source values before every HTTP write.
            if not is_demo_token(plan.token):
                for other in plan.steps:
                    applied, unchanged = observed_decisions(plan, other)
                    if not all(applied if other["status"] == "applied" else unchanged):
                        raise AutomationBlocked(
                            "Цена или ставка WB отличается от сохранённого снимка.",
                            code="external_state_changed",
                        )
            kind = step["kind"]
            validate_joint_actions(plan.token, plan.article_number, plan.steps)
            model, runner = (
                (RepricerRule, run_repricer_rule)
                if kind == "repricer"
                else (AutoBidderRule, run_autobidder_rule)
            )
            rule = model.objects.get(pk=step["rule_id"], token=plan.token)
            decisions = deepcopy(step["prepared"]["decisions"])
            guarded = CommercialGuard(plan.token).apply(decisions, kind)
            if any(
                item.get("status") == "skipped" or item.get("actionable") is False
                for item in guarded
            ):
                raise AutomationBlocked(
                    "Общая стратегия больше не разрешает сохранённые действия.",
                    code="commercial_guard_changed",
                )
            old_key, new_key = (
                ("old_price", "new_price")
                if kind == "repricer"
                else ("old_bid", "new_bid")
            )
            changes = [
                {
                    "entity_id": str(item["article_id"])
                    if kind == "repricer"
                    else f"{item['campaign_id']}:{item['article_id']}:{item.get('placement') or 'unknown'}",
                    "percent": abs(
                        Decimal(str(item[new_key])) - Decimal(str(item[old_key]))
                    )
                    / Decimal(str(item[old_key]))
                    * 100,
                }
                for item in guarded
                if Decimal(str(item[old_key])) > 0
            ]
            policy = policy_for_token(plan.token, kind, actor=actor)
            budget = fetch_daily_spend(rule) if kind == "autobidder" else None
            if (
                budget is not None
                and rule.daily_budget > 0
                and budget >= rule.daily_budget * rule.budget_stop_percent / 100
            ):
                raise AutomationBlocked(
                    "Лимит рекламного бюджета достигнут.", code="budget_reached"
                )
            ensure_automation_allowed(
                policy,
                dry_run=False,
                confirmed=True,
                change_percent=max(
                    (change["percent"] for change in changes), default=0
                ),
                entity_changes=changes,
                target_values=[item[new_key] for item in guarded],
                projected_budget=budget,
            )
            with owned_execution(owner):
                sending_started = True
                result = runner(
                    rule,
                    dry_run=False,
                    prepared={**step["prepared"], "decisions": guarded},
                )
            step["result"] = json_safe(result)
            step["status"] = (
                "applied"
                if result.get("status") == "applied"
                else "processing"
                if result.get("status") == "processing"
                else "unknown"
                if result.get("status") == "error"
                else "blocked"
            )
            step["run_ids"] = []
            for item in guarded:
                before = {
                    "value": item[old_key],
                    "campaign_id": item.get("campaign_id"),
                    "article_id": item["article_id"],
                    "placement": item.get("placement"),
                }
                after = {**before, "value": item[new_key]}
                run = record_automation_run(
                    policy,
                    actor=actor,
                    entity_id=str(item["article_id"])
                    if kind == "repricer"
                    else f"{item['campaign_id']}:{item['article_id']}:{item.get('placement') or 'unknown'}",
                    before=json_safe(before),
                    after=json_safe(after),
                    reason=f"Общий план {plan.id}: {item.get('decision', '')}",
                    status="applied" if step["status"] == "applied" else "pending",
                    can_rollback=False,
                )
                step["run_ids"].append(run.id)
            plan.status = (
                "completed"
                if all(item["status"] == "applied" for item in plan.steps)
                else "ready"
                if step["status"] == "applied"
                else (
                    "partial"
                    if any(item["status"] == "applied" for item in plan.steps)
                    else "blocked"
                )
                if step["status"] == "blocked"
                else "awaiting_confirmation"
            )
            plan.error = result.get("external_error") or ""
    except (AutomationBlocked, ValidationError) as exc:
        step["status"], plan.status, plan.error = (
            "blocked",
            "partial"
            if any(item["status"] == "applied" for item in plan.steps)
            else "blocked",
            str(exc),
        )
    except Exception as exc:
        step["status"] = "unknown" if checking or sending_started else "blocked"
        plan.status = (
            "partial"
            if checking
            or sending_started
            or any(item["status"] == "applied" for item in plan.steps)
            else "blocked"
        )
        plan.error = str(exc)[:2000]
    with transaction.atomic():
        locked = CommercialActionPlan.objects.select_for_update().get(pk=plan.id)
        if locked.revision != attempt_revision:
            raise ValidationError(
                "Результат уже обрабатывается другим исполнителем. Обновите план."
            )
        plan.revision += 1
        plan.save()
        if plan.status in ("completed", "blocked") and not any(
            item["status"]
            in ("sending", "processing", "unknown", "partial", "unchanged")
            for item in plan.steps
        ):
            release(owner)
        _audit(plan, actor, "commercial_plan_advanced")
    return plan
