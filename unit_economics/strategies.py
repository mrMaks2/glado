"""An opt-in shared guard for price and advertising changes, checked again on apply."""

from datetime import date, timedelta
from decimal import Decimal

from django.utils import timezone

from catalog.models import ProductSnapshot
from statistics_app.models import Statics
from .calculations import aggregate_economics, unit_profit
from .models import ProductStrategy
from .services import CostResolver, economics_for_stat


class CommercialGuard:
    def __init__(self, token):
        self.token = token
        self.today = timezone.localdate()
        self.policies = {
            policy.article_number: policy
            for policy in ProductStrategy.objects.filter(token=token, is_enabled=True)
        }
        self.contexts = {}
        if not self.policies:
            return
        resolver = CostResolver([token])
        self.costs = {
            article: resolver.get(token.id, article, self.today)
            for article in self.policies
        }
        stats = Statics.objects.filter(
            token=token,
            article_number_WB__in=self.policies,
            date__range=(
                self.today - timedelta(days=14),
                self.today - timedelta(days=1),
            ),
        )
        grouped = {article: [] for article in self.policies}
        for stat in stats:
            grouped[stat.article_number_WB].append(stat)
        snapshots = {}
        for snapshot in (
            ProductSnapshot.objects.filter(
                cabinet_product__cabinet__token=token,
                cabinet_product__product__external_id__in=self.policies,
                stock__isnull=False,
                data_quality="actual",
                captured_at__lte=timezone.now(),
            )
            .select_related("cabinet_product__product")
            .order_by("-captured_at")
        ):
            snapshots.setdefault(snapshot.cabinet_product.product.external_id, snapshot)
        for article, policy in self.policies.items():
            rows = grouped[article]
            economics = aggregate_economics(
                economics_for_stat(row, resolver) for row in rows
            )
            demand = policy.daily_demand
            calendar_order_rate = None
            if (
                demand is None
                and len({row.date for row in rows}) == 14
                and all(row.total_num_orders is not None for row in rows)
            ):
                calendar_order_rate = Decimal(sum(row.total_num_orders for row in rows)) / 14
                # Orders observed while stock was unavailable are censored demand.
                # No continuous availability history exists here to correct it.
            snapshot = snapshots.get(article)
            stock = (
                snapshot.stock
                if snapshot
                and snapshot.stock is not None
                and snapshot.captured_at >= timezone.now() - timedelta(hours=48)
                else None
            )
            cover = (
                Decimal(stock) / demand
                if stock is not None and demand is not None and demand > 0
                else None
            )
            self.contexts[article] = {
                "stock": stock,
                "daily_demand": demand,
                "calendar_order_rate": calendar_order_rate,
                "demand_basis": "seller_estimate" if demand is not None else "unverified_stockout_adjustment",
                "days_cover": cover,
                "next_supply_date": policy.next_supply_date,
                "economics": economics,
            }
        from leftovers.procurement import incoming_orders
        incoming = incoming_orders(token)
        for article, context in self.contexts.items():
            orders = [delivery for (sku, _variant), deliveries in incoming.items() if sku == article for delivery in deliveries]
            if orders:
                dates = [date.fromisoformat(delivery["confirmed_eta"]) for delivery in orders if not delivery["overdue"]]
                context["next_supply_date"] = min(dates) if dates else None
                context["supply_overdue"] = any(delivery["overdue"] for delivery in orders)

    def apply(self, decisions, automation_type):
        for item in decisions:
            article = str(item.get("article_id") or "")
            policy = self.policies.get(article)
            if (
                policy is None
                or item.get("status") == "skipped"
                or item.get("actionable") is False
            ):
                continue
            context = self.contexts[article]
            old = Decimal(
                str(
                    item.get(
                        "old_price" if automation_type == "repricer" else "old_bid", 0
                    )
                )
            )
            new = Decimal(
                str(
                    item.get(
                        "new_price" if automation_type == "repricer" else "new_bid", 0
                    )
                )
            )
            growing_demand = new < old if automation_type == "repricer" else new > old
            reasons = []
            if growing_demand and context.get("supply_overdue"):
                reasons.append("Общая стратегия: заказ в пути просрочен; подтвердите новую дату поставки.")
            cost = self.costs[article]
            if automation_type == "repricer":
                ad_cost = Decimal(str(item.get("metrics", {}).get("ad_cost", 0)))
                profit = (
                    unit_profit(
                        new,
                        cost.direct_unit_cost + cost.wb_unit_cost + ad_cost,
                        cost.tax_rate,
                        cost.wb_commission_rate,
                    )
                    if cost
                    else None
                )
                if profit is None or profit < policy.minimum_profit:
                    reasons.append(
                        "Общая стратегия: цена не обеспечивает минимальную прибыль товара."
                    )
            elif growing_demand:
                economics = context["economics"]
                gross = economics.get("gross_profit")
                buyouts = economics.get("buyouts_num")
                ad_cost = economics.get("ad_cost")
                allowance = (
                    gross - policy.minimum_profit * buyouts
                    if None not in (gross, buyouts)
                    else None
                )
                if (allowance is None or ad_cost is None or ad_cost >= allowance
                        or not economics.get("ad_spend_verified")):
                    reasons.append(
                        "Общая стратегия: нет подтверждённого запаса прибыльности для увеличения рекламы."
                    )
            if growing_demand:
                required_days = (
                    (max((context["next_supply_date"] - self.today).days, 0) if context["next_supply_date"] else 0)
                    + policy.safety_days
                )
                if context["stock"] is None or context["daily_demand"] is None or context["daily_demand"] <= 0:
                    reasons.append(
                        "Общая стратегия: подтвердите свежий остаток и положительную оценку спроса. Календарные заказы не восстанавливают спрос при отсутствии товара."
                    )
                elif context["stock"] <= 0 or (
                    context["days_cover"] is not None
                    and context["days_cover"] < required_days
                ):
                    reasons.append(
                        "Общая стратегия: запаса недостаточно до следующей поставки; ускорение спроса заблокировано."
                    )
            item.setdefault("metrics", {})["commercial_guard"] = {
                "stock": context["stock"],
                "demand_basis": context["demand_basis"],
                "daily_demand": float(context["daily_demand"])
                if context["daily_demand"] is not None
                else None,
                "days_cover": float(context["days_cover"])
                if context["days_cover"] is not None
                else None,
                "next_supply_date": context["next_supply_date"].isoformat()
                if context["next_supply_date"]
                else None,
                "minimum_profit": float(policy.minimum_profit),
                "blocked": bool(reasons),
            }
            if reasons:
                item["decision"] = " ".join(reasons)
                if automation_type == "repricer":
                    item.update(
                        status="skipped",
                        new_price=item["old_price"],
                        new_base_price=item["old_base_price"],
                        discount=item.get("old_discount", item["discount"]),
                    )
                else:
                    item.update(actionable=False, new_bid=item["old_bid"])
        return decisions
