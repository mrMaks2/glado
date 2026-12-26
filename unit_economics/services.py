"""Cabinet and date scoped cost lookup, including the cabinet owner's legacy costs."""

from bisect import bisect_right
from collections import defaultdict

from decimal import Decimal
from types import SimpleNamespace

from django.db.models import Count, Min, Q, Sum

from .calculations import calculate_economics
from .models import ProductCost


class CostResolver:
    def __init__(self, tokens):
        tokens = list(tokens)
        self.owners = {token.id: token.user_id for token in tokens}
        self.versions = defaultdict(list)
        self.dates = defaultdict(list)
        costs = ProductCost.objects.filter(
            Q(token_id__in=self.owners)
            | Q(token__isnull=True, user_id__in=self.owners.values())
        ).order_by("effective_from", "id")
        for cost in costs:
            key = (
                ("token", cost.token_id, cost.article_number)
                if cost.token_id
                else ("user", cost.user_id, cost.article_number)
            )
            self.versions[key].append(cost)
            self.dates[key].append(cost.effective_from)

    def get(self, token_id, article, on_date):
        for key in (
            ("token", token_id, str(article)),
            ("user", self.owners.get(token_id), str(article)),
        ):
            dates = self.dates.get(key)
            if not dates:
                continue
            index = bisect_right(dates, on_date) - 1
            if index >= 0:
                return self.versions[key][index]
        return None


def economics_for_stat(row, resolver):
    cost = resolver.get(row.token_id, row.article_number_WB, row.date)
    result = calculate_economics(
        revenue=row.total_sum_orders,
        orders=row.total_num_orders,
        buyouts_sum=row.buyouts_sum,
        buyouts_num=row.buyouts_num,
        ad_cost=row.adv_expenses,
        cost=cost,
    )
    result["ad_spend_source"] = getattr(row, "ad_spend_source", "legacy_unverified")
    return result


def summary_observations(queryset, resolver, start, end, *, dashboard=False):
    """Stream SKU observations in order, preserving price changes and unknown values."""
    fields = ("total_num_orders", "total_sum_orders", "buyouts_num", "buyouts_sum", "adv_expenses")
    keys = ("token_id", "article_number_WB", "product_name", "ad_spend_source")
    if dashboard:
        fields += ("total_clicks", "total_basket")
        keys += ("article_number_seller", "img_url")
    if any(start < day <= end for dates in resolver.dates.values() for day in dates):
        # A change in costs can make the same turnover produce a different profit.
        ordered = queryset.order_by("token_id", "article_number_WB", "date")
        for values in ordered.values(*keys, *fields, "date").iterator(chunk_size=1000):
            yield SimpleNamespace(**values)
        return
    # With constant costs every monetary component is additive. Group by source
    # and title too, so the first observed title and spend provenance are retained.
    annotations = {"observations": Count("*"), "first_date": Min("date")}
    for field in fields:
        annotations["sum_" + field] = Sum(field)
        annotations["count_" + field] = Count(field)
    grouped = queryset.values(*keys).annotate(**annotations).order_by(
        "token_id", "article_number_WB", "first_date"
    )
    for item in grouped.iterator(chunk_size=1000):
        values = {key: item[key] for key in keys}
        for field in fields:
            value = item["sum_" + field] if item["count_" + field] == item["observations"] else None
            if isinstance(value, Decimal):
                value = value.quantize(Decimal("0.01"))
            values[field] = value
        yield SimpleNamespace(date=item["first_date"], **values)
