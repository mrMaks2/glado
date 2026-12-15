"""Shared worksheet/funnel arithmetic, preserving unknown values and units."""


ABSOLUTE_FIELDS = (
    "ad_views", "ad_clicks", "ad_basket", "ad_orders_count", "ad_orders_sum", "ad_cost",
    "views", "clicks", "basket", "orders_count", "orders_sum", "buyouts_count", "buyouts_sum",
)


def ratio(numerator, denominator, multiplier=1):
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return round(numerator / denominator * multiplier, 2)


def derive_metrics(metrics):
    for key, numerator, denominator, multiplier in (
        ("ctr", "clicks", "views", 100),
        ("ad_ctr", "ad_clicks", "ad_views", 100),
        ("cr1", "basket", "clicks", 100),
        ("ad_cr1", "ad_basket", "ad_clicks", 100),
        ("cr2", "orders_count", "basket", 100),
        ("ad_cr2", "ad_orders_count", "ad_basket", 100),
        ("cv", "orders_count", "views", 100),
        ("ad_cv", "ad_orders_count", "ad_views", 100),
        ("cpc", "ad_cost", "ad_clicks", 1),
        ("cpo", "ad_cost", "ad_orders_count", 1),
        ("cpm", "ad_cost", "ad_views", 1000),
        ("drr_orders", "ad_cost", "orders_sum", 100),
        ("drr_ad_orders", "ad_cost", "ad_orders_sum", 100),
        ("drr_buyouts", "ad_cost", "buyouts_sum", 100),
        ("avg_order_price", "orders_sum", "orders_count", 1),
        ("ad_avg_order_price", "ad_orders_sum", "ad_orders_count", 1),
    ):
        metrics[key] = ratio(metrics.get(numerator), metrics.get(denominator), multiplier)
    return metrics


def detailed_metrics(stat, metric_type):
    metrics = {key: None for key in ABSOLUTE_FIELDS}
    if metric_type == "all":
        metrics.update(
            article=stat.article_number_WB, token_id=stat.token_id,
            product_name=stat.product_name, img_url=stat.img_url,
            comments=stat.comments or "", orders_count=stat.total_num_orders,
            orders_sum=stat.total_sum_orders, buyouts_count=stat.buyouts_num,
            buyouts_sum=stat.buyouts_sum,
            ad_spend_source=getattr(stat, "ad_spend_source", "legacy_unverified"),
            buyouts_missing_price_count=stat.buyouts_missing_price_count,
            # Historical total_views contained synthetic zero/openings.
            views=None, clicks=stat.total_clicks, basket=stat.total_basket,
            ad_cost=stat.adv_expenses, ad_views=stat.views_PK,
            ad_clicks=stat.clicks_PK, ad_basket=stat.basket_PK,
            ad_orders_count=stat.orders_num_PK, ad_orders_sum=stat.orders_sum_PK,
        )
    elif metric_type in ("search", "rack"):
        suffix = "AYK" if metric_type == "search" else "APK"
        for key, field in (("views", "views"), ("clicks", "clicks"), ("basket", "basket"), ("orders_count", "orders")):
            metrics[key] = getattr(stat, f"{field}_{suffix}")
            metrics["ad_" + key] = metrics[key]
        metrics["ad_cost"] = getattr(stat, f"cost_{suffix}")
        # No per-placement revenue exists in Statics. Never copy seller totals.
        metrics["ad_orders_sum"] = None
    else:
        raise ValueError("Unknown report slice")
    derive_metrics(metrics)
    for field in ("views", "clicks", "basket", "orders_count", "orders_sum", "avg_order_price", "ctr", "cr1", "cr2"):
        metrics["organic_" + field] = None
    metrics["drr_organic_orders"] = None
    return metrics
