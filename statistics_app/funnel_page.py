"""Bound the size of the interactive funnel without changing period totals."""
from collections import defaultdict
from datetime import timedelta

from django.db.models import Count, Q, Sum

from .metric_formulas import derive_metrics, detailed_metrics
from .views import get_russian_day_name

PAGE_SIZE = 150
FIELDS = {
    "ad_views": "views_PK", "ad_clicks": "clicks_PK", "ad_basket": "basket_PK", "ad_cost": "adv_expenses",
    "ad_orders_count": "orders_num_PK", "ad_orders_sum": "orders_sum_PK", "clicks": "total_clicks",
    "basket": "total_basket", "orders_count": "total_num_orders", "orders_sum": "total_sum_orders",
    "buyouts_count": "buyouts_num", "buyouts_sum": "buyouts_sum",
}


def aggregate_all(rows):
    # Missing observations propagate to the total; a missing spend must not become zero.
    expressions = {}
    for key, column in FIELDS.items():
        expressions["n_" + key] = Count(column)
        expressions["sum_" + key] = Sum(column)
    data = rows.aggregate(n_rows=Count("*"), n_articles=Count("article_number_WB", distinct=True), **expressions)
    totals = {key: data["sum_" + key] if data["n_" + key] == data["n_rows"] else None for key in FIELDS}
    totals.update(views=None, organic_orders_count=None, organic_orders_sum=None)
    return data["n_rows"], data["n_articles"], derive_metrics(totals)


def funnel_page(rows, start, end, page, *, matching=None, expected_articles=0, aligned_page=None):
    total, article_count, metrics = aggregate_all(rows)
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    number = min(page, pages)
    offset = (number - 1) * PAGE_SIZE
    dates = [(start + timedelta(days=day)).isoformat() for day in range((end - start).days + 1)]
    subset = rows.select_related(None).order_by("date", "article_number_WB")
    if matching is None:
        subset = subset[offset:offset + PAGE_SIZE]
    else:
        # Keep comparison aligned to the same articles and offsets, even across gaps.
        condition = Q(pk__in=[])
        for day_index, matched_ids in matching.items():
            condition |= Q(date=start + timedelta(days=day_index), article_number_WB__in=matched_ids)
        subset = subset.filter(condition)
    daily, keys = defaultdict(dict), defaultdict(list)
    for row in subset:
        daily[row.date.isoformat()][row.article_number_WB] = {"all": detailed_metrics(row, "all")}
        keys[(row.date - start).days].append(row.article_number_WB)
    return {
        "articles_count": article_count,
        "data_quality": {
            "period_complete": bool(total and total == len(dates) * max(expected_articles, article_count)
                                    and metrics["orders_count"] is not None),
            "observed": total, "expected": len(dates) * max(expected_articles, article_count),
            "alignment": "primary_day_offset_and_article" if matching is not None else "date_and_article",
            "total_impressions": "unavailable", "organic_attribution": "unavailable",
        },
        "dates": dates, "daily_stats": dict(daily), "totals": {"all": metrics},
        "dates_data": {d: {"day_name": get_russian_day_name(start + timedelta(days=i))}
                       for i, d in enumerate(dates)},
        "page": aligned_page or {"number": number, "pages": pages, "first": offset + 1,
                 "last": min(offset + PAGE_SIZE, total), "total": total},
    }, keys
