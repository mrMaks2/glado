"""Bounded daily summaries shared by coverage, chart and comparison KPIs."""

from collections import defaultdict
from decimal import Decimal
from itertools import groupby
from operator import attrgetter
from types import SimpleNamespace

from django.db.models import Count, Max, Min, Q, Sum

from unit_economics.calculations import EconomicsTotals, aggregate_economics
from unit_economics.services import economics_for_stat, summary_observations


CHART_FIELDS = {
    "revenue": "total_sum_orders",
    "orders": "total_num_orders",
    "ad_spend": "adv_expenses",
}


def _has_duplicates(rows, days):
    # The unique key includes user_id. With a single user for each token/day
    # a duplicate SKU is impossible. Check mixed-owner days explicitly.
    mixed = {row["date"] for row in days if row["first_user"] != row["last_user"]}
    return bool(mixed) and (
        rows.filter(date__in=mixed)
        .order_by()
        .values("date", "token_id", "article_number_WB")
        .annotate(n=Count("*"))
        .filter(n__gt=1)
        .exists()
    )


def _coverage(rows, days, period_days, product_count):
    expected = period_days * product_count
    observed = sum(row["n"] for row in days)
    orders = sum(row["known_total_num_orders"] for row in days)
    day_count = len({row["date"] for row in days})
    duplicate = _has_duplicates(rows, days)
    complete = bool(expected and orders == observed == expected and not duplicate)
    if duplicate:
        reason = "duplicate"
    elif orders < observed:
        reason = "missing_field"
    elif day_count < period_days:
        reason = "missing_days"
    else:
        reason = "" if complete else "missing_products"
    return dict(observed=observed, orders=orders, days=day_count,
                expected=expected, complete=complete, reason=reason)


def _chart(days):
    by_date = defaultdict(list)
    for row in days:
        by_date[row["date"]].append(row)
    for date, group in sorted(by_date.items()):
        result = {"date": date}
        for key, field in CHART_FIELDS.items():
            complete = all(row["known_" + field] == row["n"] for row in group)
            result[key] = sum(row["sum_" + field] for row in group) if complete else None
        yield result


def daily_report(rows, start, end, product_count, *, include_economics):
    """Read both periods once. The result has at most one row per token/day."""
    period_days = (end - start).days + 1
    fields = list(CHART_FIELDS.values())
    annotations = {}
    if include_economics:
        fields.extend(("buyouts_num", "buyouts_sum"))
        annotations["verified"] = Count("pk", filter=Q(ad_spend_source="wb_campaign_sku"))
    for field in fields:
        annotations["sum_" + field] = Sum(field)
        annotations["known_" + field] = Count(field)
    grouped = (
        rows.order_by()
        .values("token_id", "date")
        .annotate(n=Count("*"), first_user=Min("user_id"), last_user=Max("user_id"), **annotations)
    )
    current, previous = [], []
    for row in grouped:
        (current if row["date"] >= start else previous).append(row)
    coverage = {
        "current": _coverage(rows, current, period_days, product_count),
        "previous": _coverage(rows, previous, period_days, product_count),
    }

    def observations(days):
        # Without costs, the comparison KPIs are additive. Keep unknown values
        # and mark ad spend verified only if every contributing row is verified.
        for day in days:
            yield SimpleNamespace(
                token_id=day["token_id"], article_number_WB="", date=day["date"],
                ad_spend_source="wb_campaign_sku" if day["verified"] == day["n"] else "unverified",
                **{f: day["sum_" + f] if day["known_" + f] == day["n"] else None for f in fields},
            )

    totals = (observations(current), observations(previous)) if include_economics else None
    return coverage, list(_chart(current)), totals



def with_ad_spend(summary):
    revenue = summary["revenue"]
    ad_spend = summary["ad_cost"]
    return {
        **summary, "ad_spend": ad_spend,
        "drr": ad_spend / revenue * 100 if ad_spend is not None and revenue not in (None, 0) else None,
    }


def period_summary(observations, costs):
    return with_ad_spend(aggregate_economics(economics_for_stat(row, costs) for row in observations))


def _sum_present(rows, field):
    values = [getattr(row, field) for row in rows if getattr(row, field) is not None]
    return sum(values, Decimal("0")) if values else None


def product_rows(queryset, costs, start, end, current_totals):
    """Yield the sortable fields and any observation deferred until page selection."""
    observations = summary_observations(queryset, costs, start, end, dashboard=True)
    for (token_pk, sku), group in groupby(observations, attrgetter("token_id", "article_number_WB")):
        rows = list(group)
        first = rows[0]
        if current_totals is None and len(rows) == 1:
            # The daily report already covers every SKU. Without costs there
            # is no profit ranking. Defer the full breakdown to the visible page.
            item = with_ad_spend({
                "orders": first.total_num_orders, "revenue": first.total_sum_orders,
                "ad_cost": first.adv_expenses, "profit": None,
                "ad_spend_verified": first.ad_spend_source == "wb_campaign_sku",
            })
            item["clicks"] = Decimal(first.total_clicks) if first.total_clicks is not None else None
            item["baskets"] = Decimal(first.total_basket) if first.total_basket is not None else None
            deferred = first
        else:
            product_totals = EconomicsTotals()
            for row in rows:
                economics = economics_for_stat(row, costs)
                if current_totals is not None:
                    current_totals.add(economics)
                product_totals.add(economics)
            item = with_ad_spend(product_totals.summary())
            item["clicks"] = _sum_present(rows, "total_clicks")
            item["baskets"] = _sum_present(rows, "total_basket")
            deferred = None
        item.update(
            article_id=sku, token_id=token_pk, vendor_code=first.article_number_seller or "",
            name=first.product_name or "", image=first.img_url or "", views=None, ctr=None,
        )
        item["cr"] = item["orders"] / item["baskets"] * 100 if item["orders"] is not None and item["baskets"] else None
        yield item, deferred


def product_page(entries, costs):
    products = []
    for item, deferred in entries:
        if deferred is not None:
            item.update(period_summary([deferred], costs))
        products.append(item)
    return products
