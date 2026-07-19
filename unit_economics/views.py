from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.http import JsonResponse
from rest_framework.decorators import api_view, permission_classes

from common.frontend_api import HasUnitEconomicsAccess, json_safe, parse_payload
from common.wb_api import get_accessible_wb_tokens, get_user_wb_token, parse_date_pair
from catalog.services import normalized_article_ids
from statistics_app.models import Statics

from .models import ProductCost


def _serialize_cost(cost):
    return {
        "article_number": cost.article_number,
        "cost_price": cost.cost_price,
        "packaging_cost": cost.packaging_cost,
        "other_cost": cost.other_cost,
        "tax_rate": cost.tax_rate,
    }


@api_view(["GET", "POST"])
@permission_classes([HasUnitEconomicsAccess])
def product_costs_api(request):
    if request.method == "GET":
        costs = ProductCost.objects.filter(user=request.user).order_by("article_number")
        return JsonResponse({"success": True, "costs": json_safe([_serialize_cost(cost) for cost in costs])})

    data = parse_payload(request)
    items = data.get("costs") or []
    if isinstance(items, dict):
        items = [items]
    saved = []
    for item in items:
        article = str(item.get("article_number") or item.get("article") or "").strip()
        if not article:
            continue
        cost, _ = ProductCost.objects.update_or_create(
            user=request.user,
            article_number=article,
            defaults={
                "cost_price": Decimal(str(item.get("cost_price") or 0)),
                "packaging_cost": Decimal(str(item.get("packaging_cost") or 0)),
                "other_cost": Decimal(str(item.get("other_cost") or 0)),
                "tax_rate": Decimal(str(item.get("tax_rate") or 0)),
            },
        )
        saved.append(_serialize_cost(cost))
    return JsonResponse({"success": True, "costs": json_safe(saved)})


@api_view(["POST"])
@permission_classes([HasUnitEconomicsAccess])
def unit_economics_summary_api(request):
    data = parse_payload(request)
    date_from, date_to = parse_date_pair(data, default_days=14)
    articles_raw = str(data.get("articles") or "").replace(";", ",")
    articles = [item.strip() for item in articles_raw.split(",") if item.strip()]
    token_id = data.get("token_id") or data.get("cabinet")
    token_articles = None

    if token_id:
        try:
            token = get_user_wb_token(request.user, token_id)
        except ValidationError as exc:
            return JsonResponse({"success": False, "error": str(exc)}, status=400)

        token_articles = normalized_article_ids(token)
        if articles:
            invalid_articles = [article for article in articles if article not in token_articles]
            if invalid_articles:
                return JsonResponse(
                    {
                        "success": False,
                        "error": f"Артикулы не относятся к выбранному кабинету: {', '.join(invalid_articles)}",
                    },
                    status=400,
                )
        else:
            articles = token_articles

    queryset = Statics.objects.filter(date__range=(date_from, date_to))
    if token_id:
        queryset = queryset.filter(token=token)
    else:
        queryset = queryset.filter(token__in=get_accessible_wb_tokens(request.user))
    if articles:
        queryset = queryset.filter(article_number_WB__in=articles)
    elif token_articles == []:
        queryset = queryset.none()

    stats = (
        queryset.values("article_number_WB", "product_name")
        .annotate(
            revenue=Sum("total_sum_orders"),
            buyouts_sum=Sum("buyouts_sum"),
            buyouts_num=Sum("buyouts_num"),
            orders=Sum("total_num_orders"),
            ad_cost=Sum("adv_expenses"),
        )
        .order_by("article_number_WB")
    )
    costs = {item.article_number: item for item in ProductCost.objects.filter(user=request.user)}
    rows = []
    total_fields = ("revenue", "buyouts_sum", "cogs", "tax", "ad_cost", "profit")
    totals = {field: Decimal("0") for field in total_fields}
    complete = {field: True for field in total_fields}
    for row in stats:
        article = row["article_number_WB"]
        cost = costs.get(article)
        unit_cost = cost.cost_price + cost.packaging_cost + cost.other_cost if cost else None
        tax_rate = cost.tax_rate if cost else None
        buyouts_num = row.get("buyouts_num")
        buyouts_sum = row.get("buyouts_sum")
        revenue = row.get("revenue")
        ad_cost = row.get("ad_cost")
        cogs = buyouts_num * unit_cost if buyouts_num is not None and unit_cost is not None else None
        tax = buyouts_sum * tax_rate / 100 if buyouts_sum is not None and tax_rate is not None else None
        gross_profit = buyouts_sum - cogs - tax if None not in (buyouts_sum, cogs, tax) else None
        profit = gross_profit - ad_cost if gross_profit is not None and ad_cost is not None else None
        margin = profit / buyouts_sum * 100 if profit is not None and buyouts_sum not in (None, 0) else None
        break_even_drr = gross_profit / buyouts_sum * 100 if gross_profit is not None and buyouts_sum not in (None, 0) else None
        rows.append(
            {
                "article": article,
                "product_name": row["product_name"],
                "orders": row.get("orders"),
                "buyouts_num": buyouts_num,
                "revenue": revenue,
                "buyouts_sum": buyouts_sum,
                "unit_cost": unit_cost,
                "cogs": round(cogs, 2) if cogs is not None else None,
                "tax": round(tax, 2) if tax is not None else None,
                "ad_cost": ad_cost,
                "profit": round(profit, 2) if profit is not None else None,
                "margin": round(margin, 2) if margin is not None else None,
                "break_even_drr": round(break_even_drr, 2) if break_even_drr is not None else None,
                "data_quality": "estimated" if profit is not None else "missing",
            }
        )
        values = {
            "revenue": revenue,
            "buyouts_sum": buyouts_sum,
            "cogs": cogs,
            "tax": tax,
            "ad_cost": ad_cost,
            "profit": profit,
        }
        for field, value in values.items():
            if value is None:
                complete[field] = False
            else:
                totals[field] += value

    for field in total_fields:
        if not rows or not complete[field]:
            totals[field] = None
    totals["margin"] = (
        round(totals["profit"] / totals["buyouts_sum"] * 100, 2)
        if totals["profit"] is not None and totals["buyouts_sum"] not in (None, 0)
        else None
    )
    totals["data_quality"] = "estimated" if totals["profit"] is not None else "missing"
    return JsonResponse(json_safe({"success": True, "date_from": date_from, "date_to": date_to, "summary": totals, "rows": rows}))
