"""Daily SKU observations. Money comes from SKU rows, never allocated by views."""
from decimal import Decimal, InvalidOperation


def numeric(value, *, money=False):
    try:
        result = Decimal(str(value))
        if not result.is_finite() or result < 0:
            return None
        if money:
            return result
        return int(result) if result == result.to_integral_value() else None
    except (ValueError, TypeError, InvalidOperation):
        return None


def add(bucket, key, value):
    bucket[key] = bucket[key] + value if bucket[key] is not None and value is not None else None


def daily_article_statistics(campaign_stats, search_campaign_dict, rack_campaign_dict,
                             report_data, article_number, date_str, advert_expenses,
                             *, sales_present=False):
    # advert_expenses is retained for caller compatibility. It is campaign cash
    # activity and cannot replace the observed expense of this SKU.
    report_keys = ("openCardCount", "addToCartCount", "ordersCount", "ordersSumRub")
    stats = {key: None for key in report_keys}
    report_seen = False
    for row in report_data or []:
        day = str(row.get("dt") or "")[:10]
        if day != date_str or str(row.get("nmID") or row.get("nmId") or "") != str(article_number):
            continue
        if not report_seen:
            stats.update({key: 0 for key in report_keys})
        report_seen = True
        for key in report_keys:
            add(stats, key, numeric(row.get(key), money=key == "ordersSumRub"))

    expected_campaigns = {str(value) for value in (*search_campaign_dict, *rack_campaign_dict)}
    observed_campaigns = {str(row.get("advertId")) for row in campaign_stats or [] if isinstance(row, dict)}
    complete_ads = isinstance(campaign_stats, list) and expected_campaigns.issubset(observed_campaigns)
    for key in ("views_total", "clicks_total", "atbs_total", "orders_total", "sum_total", "adv_expenses",
                "views_AYK", "clicks_AYK", "basket_AYK", "orders_AYK", "cost_AYK",
                "views_APK", "clicks_APK", "basket_APK", "orders_APK", "cost_APK"):
        stats[key] = 0 if complete_ads else None
    ads_seen = False
    for campaign in campaign_stats or []:
        campaign_id = campaign.get("advertId")
        suffix = "AYK" if campaign_id in search_campaign_dict else "APK" if campaign_id in rack_campaign_dict else None
        for day in campaign.get("days") or []:
            if str(day.get("date") or "")[:10] != date_str:
                continue
            for app in day.get("apps") or []:
                for row in app.get("nms") or []:
                    if str(row.get("nmId") or row.get("nmID") or "") != str(article_number):
                        continue
                    ads_seen = True
                    for target, source in (("views_total", "views"), ("clicks_total", "clicks"),
                                           ("atbs_total", "atbs"), ("orders_total", "orders"),
                                           ("sum_total", "sum_price"), ("adv_expenses", "sum")):
                        add(stats, target, numeric(row.get(source), money=source in ("sum", "sum_price")))
                    if suffix:
                        for target, source in (("views", "views"), ("clicks", "clicks"),
                                               ("basket", "atbs"), ("orders", "orders"), ("cost", "sum")):
                            add(stats, target + "_" + suffix, numeric(row.get(source), money=source == "sum"))
    if not (report_seen or ads_seen or sales_present):
        return None
    stats.update(total_views=None, total_clicks=stats["openCardCount"], total_basket=stats["addToCartCount"],
                 total_num_orders=stats["ordersCount"], total_sum_orders=stats["ordersSumRub"],
                 views_PK=stats["views_total"], clicks_PK=stats["clicks_total"], basket_PK=stats["atbs_total"],
                 orders_num_PK=stats["orders_total"], orders_sum_PK=stats["sum_total"],
                 ad_spend_source="wb_campaign_sku" if stats["adv_expenses"] is not None else "missing")
    return stats
