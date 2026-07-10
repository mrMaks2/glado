from collections import defaultdict
from datetime import datetime
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum

from common.wb_api import number, wb_request
from statistics_app.models import Statics

from .models import ExternalAnalyticsSnapshot, FinanceReportRow


DETAIL_REPORT_URL = "https://statistics-api.wildberries.ru/api/v5/supplier/reportDetailByPeriod"


def decimal_value(value):
    return Decimal(str(round(number(value), 2)))


def json_ready(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {key: json_ready(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_ready(item) for item in value]
    return value


def parse_wb_date(value, fallback_date):
    if not value:
        return fallback_date
    text = str(value)
    for pattern in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(text[:19] if "T" in text else text[:10], pattern).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        return fallback_date


def fetch_wb_finance_rows(token, date_from, date_to):
    rows = []
    rrd_id = 0
    for _ in range(8):
        batch = wb_request(
            "GET",
            DETAIL_REPORT_URL,
            token.wb_api_token,
            params={
                "dateFrom": date_from.isoformat(),
                "dateTo": date_to.isoformat(),
                "rrdid": rrd_id,
                "limit": 100000,
            },
            timeout=70,
        )
        if not isinstance(batch, list) or not batch:
            break
        rows.extend(batch)
        last_rrd = batch[-1].get("rrd_id") or batch[-1].get("rrdId")
        if not last_rrd or int(last_rrd) == int(rrd_id):
            break
        rrd_id = int(last_rrd)
        if len(batch) < 100000:
            break
    return rows


def aggregate_wb_finance_rows(rows, fallback_date):
    grouped = {}
    for row in rows:
        report_date = parse_wb_date(row.get("sale_dt") or row.get("rr_dt") or row.get("order_dt"), fallback_date)
        article = str(row.get("nm_id") or row.get("nmId") or row.get("sa_name") or "Без артикула")
        key = (report_date, article)
        revenue = decimal_value(row.get("retail_amount") or row.get("retail_price_withdisc_rub"))
        payout = decimal_value(row.get("ppvz_for_pay"))
        logistics = decimal_value(number(row.get("delivery_rub")) + number(row.get("return_amount")))
        storage = decimal_value(row.get("storage_fee"))
        penalties = decimal_value(number(row.get("penalty")) + number(row.get("deduction")))
        commission = max(Decimal("0.00"), revenue - payout - logistics - storage - penalties)
        order_count = decimal_value(row.get("quantity") or (1 if revenue else 0))

        item = grouped.setdefault(
            key,
            {
                "report_date": report_date,
                "article_number": article,
                "supplier_article": str(row.get("sa_name") or row.get("supplier_article") or ""),
                "product_name": str(row.get("subject_name") or row.get("doc_type_name") or ""),
                "revenue": Decimal("0.00"),
                "buyouts": Decimal("0.00"),
                "orders": Decimal("0.00"),
                "commission": Decimal("0.00"),
                "logistics": Decimal("0.00"),
                "storage": Decimal("0.00"),
                "penalties": Decimal("0.00"),
                "payout": Decimal("0.00"),
                "raw_payload": {"sample": row},
            },
        )
        item["revenue"] += revenue
        item["buyouts"] += revenue
        item["orders"] += order_count
        item["commission"] += commission
        item["logistics"] += logistics
        item["storage"] += storage
        item["penalties"] += penalties
        item["payout"] += payout

    return list(grouped.values())


def aggregate_demo_finance_rows_from_stats(user, token, date_from, date_to):
    rows = (
        Statics.objects.filter(user=user, token=token, date__range=(date_from, date_to))
        .values("date", "article_number_WB", "article_number_seller", "product_name")
        .annotate(
            revenue=Sum("total_sum_orders"),
            buyouts=Sum("buyouts_sum"),
            orders=Sum("total_num_orders"),
            ad_cost=Sum("adv_expenses"),
        )
    )
    result = []
    for row in rows:
        revenue = decimal_value(row.get("revenue"))
        buyouts = decimal_value(row.get("buyouts"))
        orders = decimal_value(row.get("orders"))
        ad_cost = decimal_value(row.get("ad_cost"))
        logistics = decimal_value(number(orders) * 65)
        commission = decimal_value(number(buyouts) * 0.18)
        payout = buyouts - commission - logistics - ad_cost
        result.append(
            {
                "report_date": row["date"],
                "article_number": row["article_number_WB"],
                "supplier_article": row["article_number_seller"] or "",
                "product_name": row["product_name"] or "",
                "revenue": revenue,
                "buyouts": buyouts,
                "orders": orders,
                "commission": commission,
                "logistics": logistics,
                "storage": Decimal("0.00"),
                "penalties": Decimal("0.00"),
                "ad_cost": ad_cost,
                "payout": payout,
                "raw_payload": {"source": "local_demo_statics"},
            }
        )
    return result


def attach_ad_costs(user, token, rows):
    if not rows:
        return rows
    dates = {row["report_date"] for row in rows}
    articles = {row["article_number"] for row in rows}
    ad_rows = (
        Statics.objects.filter(user=user, token=token, date__in=dates, article_number_WB__in=articles)
        .values("date", "article_number_WB")
        .annotate(ad_cost=Sum("adv_expenses"))
    )
    ad_costs = {
        (row["date"], row["article_number_WB"]): decimal_value(row.get("ad_cost"))
        for row in ad_rows
    }
    for row in rows:
        row["ad_cost"] = row.get("ad_cost", ad_costs.get((row["report_date"], row["article_number"]), Decimal("0.00")))
        row["payout"] = row["payout"] - row["ad_cost"]
    return rows


@transaction.atomic
def save_finance_snapshot(user, token, rows):
    saved = 0
    for row in rows:
        FinanceReportRow.objects.update_or_create(
            user=user,
            token=token,
            report_date=row["report_date"],
            article_number=row["article_number"],
            defaults={
                "supplier_article": row.get("supplier_article", ""),
                "product_name": row.get("product_name", ""),
                "revenue": row.get("revenue", Decimal("0.00")),
                "buyouts": row.get("buyouts", Decimal("0.00")),
                "orders": row.get("orders", Decimal("0.00")),
                "commission": row.get("commission", Decimal("0.00")),
                "logistics": row.get("logistics", Decimal("0.00")),
                "storage": row.get("storage", Decimal("0.00")),
                "penalties": row.get("penalties", Decimal("0.00")),
                "ad_cost": row.get("ad_cost", Decimal("0.00")),
                "payout": row.get("payout", Decimal("0.00")),
                "raw_payload": row.get("raw_payload", {}),
            },
        )
        saved += 1
    return saved


def read_finance_summary(user, token, date_from, date_to):
    rows = (
        FinanceReportRow.objects.filter(user=user, token=token, report_date__range=(date_from, date_to))
        .values("article_number", "product_name")
        .annotate(
            revenue=Sum("revenue"),
            buyouts=Sum("buyouts"),
            orders=Sum("orders"),
            commission=Sum("commission"),
            logistics=Sum("logistics"),
            storage=Sum("storage"),
            penalties=Sum("penalties"),
            ad_cost=Sum("ad_cost"),
            payout=Sum("payout"),
        )
        .order_by("article_number")
    )
    summary = defaultdict(Decimal)
    items = []
    for row in rows:
        item = {
            "article": row["article_number"],
            "product_name": row["product_name"],
            "revenue": row.get("revenue") or Decimal("0.00"),
            "buyouts": row.get("buyouts") or Decimal("0.00"),
            "orders": row.get("orders") or Decimal("0.00"),
            "commission": row.get("commission") or Decimal("0.00"),
            "logistics": row.get("logistics") or Decimal("0.00"),
            "storage": row.get("storage") or Decimal("0.00"),
            "penalties": row.get("penalties") or Decimal("0.00"),
            "ad_cost": row.get("ad_cost") or Decimal("0.00"),
            "payout": row.get("payout") or Decimal("0.00"),
        }
        items.append(item)
        for key in ["revenue", "buyouts", "orders", "commission", "logistics", "storage", "penalties", "ad_cost", "payout"]:
            summary[key] += item[key]

    last_updated = (
        FinanceReportRow.objects.filter(user=user, token=token, report_date__range=(date_from, date_to))
        .order_by("-updated_at")
        .values_list("updated_at", flat=True)
        .first()
    )
    return {
        "source": "finance_snapshot",
        "summary": dict(summary),
        "rows": items,
        "last_updated_at": last_updated,
        "is_loaded": bool(items),
    }


def build_external_analytics(user, token, date_from, date_to):
    stats = (
        Statics.objects.filter(user=user, token=token, date__range=(date_from, date_to))
        .values("article_number_WB", "product_name")
        .annotate(
            views=Sum("total_views"),
            clicks=Sum("total_clicks"),
            baskets=Sum("total_basket"),
            orders=Sum("total_num_orders"),
            revenue=Sum("total_sum_orders"),
            ad_cost=Sum("adv_expenses"),
        )
        .order_by("article_number_WB")
    )

    rows = []
    totals = defaultdict(Decimal)
    for row in stats:
        views = Decimal(str(number(row.get("views"))))
        clicks = Decimal(str(number(row.get("clicks"))))
        baskets = Decimal(str(number(row.get("baskets"))))
        orders = Decimal(str(number(row.get("orders"))))
        revenue = Decimal(str(number(row.get("revenue"))))
        ad_cost = Decimal(str(number(row.get("ad_cost"))))
        ctr = decimal_value(float(clicks / views * 100)) if views else Decimal("0.00")
        cr = decimal_value(float(orders / clicks * 100)) if clicks else Decimal("0.00")
        acos = decimal_value(float(ad_cost / revenue * 100)) if revenue else Decimal("0.00")
        item = {
            "article": row["article_number_WB"],
            "product_name": row.get("product_name") or "",
            "views": views,
            "clicks": clicks,
            "baskets": baskets,
            "orders": orders,
            "revenue": revenue,
            "ad_cost": ad_cost,
            "ctr": ctr,
            "cr": cr,
            "acos": acos,
        }
        rows.append(item)
        for key in ["views", "clicks", "baskets", "orders", "revenue", "ad_cost"]:
            totals[key] += item[key]

    totals["ctr"] = decimal_value(float(totals["clicks"] / totals["views"] * 100)) if totals["views"] else Decimal("0.00")
    totals["cr"] = decimal_value(float(totals["orders"] / totals["clicks"] * 100)) if totals["clicks"] else Decimal("0.00")
    totals["acos"] = decimal_value(float(totals["ad_cost"] / totals["revenue"] * 100)) if totals["revenue"] else Decimal("0.00")

    metrics = {
        "summary": dict(totals),
        "rows": rows[:1000],
        "benchmarks": {
            "ctr_target": 1.2,
            "cr_target": 8.0,
            "acos_target": 12.0,
        },
    }
    ExternalAnalyticsSnapshot.objects.create(
        user=user,
        token=token,
        source="local_stats",
        period_start=date_from,
        period_end=date_to,
        metrics=json_ready(metrics),
        raw_payload={"source": "statics"},
    )
    return metrics
