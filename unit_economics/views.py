from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.http import JsonResponse
from rest_framework.decorators import api_view, permission_classes

from common.frontend_api import HasUnitEconomicsAccess, json_safe, parse_payload
from common.wb_api import get_accessible_wb_tokens, get_user_wb_token, parse_date_pair
from catalog.services import normalized_article_ids
from statistics_app.models import Statics

from .models import ProductCost


COST_FIELDS = {
    "cost_price": ("Себестоимость", Decimal("0.00"), Decimal("9999999999.99")),
    "packaging_cost": ("Упаковка", Decimal("0.00"), Decimal("9999999999.99")),
    "other_cost": ("Прочие расходы", Decimal("0.00"), Decimal("9999999999.99")),
    "tax_rate": ("Налог", Decimal("6.00"), Decimal("100.00")),
    "wb_commission_rate": ("Комиссия WB", Decimal("0.00"), Decimal("100.00")),
    "logistics_cost": ("Логистика", Decimal("0.00"), Decimal("9999999999.99")),
    "storage_cost": ("Хранение", Decimal("0.00"), Decimal("9999999999.99")),
    "penalty_cost": ("Штрафы", Decimal("0.00"), Decimal("9999999999.99")),
    "paid_acceptance_cost": ("Платная приёмка", Decimal("0.00"), Decimal("9999999999.99")),
}


def _parse_cost_values(item):
    values = {}
    for field, (label, default, maximum) in COST_FIELDS.items():
        raw_value = item.get(field)
        if raw_value in (None, ""):
            raw_value = default
        try:
            value = Decimal(str(raw_value))
        except (InvalidOperation, TypeError, ValueError):
            raise ValidationError(f"Поле «{label}» должно содержать число.") from None
        if not value.is_finite() or value < 0:
            raise ValidationError(f"Поле «{label}» не может быть отрицательным.")
        if value > maximum:
            suffix = "%" if field.endswith("_rate") else "₽"
            raise ValidationError(f"Поле «{label}» не может превышать {maximum} {suffix}.")
        values[field] = value
    return values


def _serialize_cost(cost):
    return {
        "article_number": cost.article_number,
        "cost_price": cost.cost_price,
        "packaging_cost": cost.packaging_cost,
        "other_cost": cost.other_cost,
        "tax_rate": cost.tax_rate,
        "wb_commission_rate": cost.wb_commission_rate,
        "logistics_cost": cost.logistics_cost,
        "storage_cost": cost.storage_cost,
        "penalty_cost": cost.penalty_cost,
        "paid_acceptance_cost": cost.paid_acceptance_cost,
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
    if not isinstance(items, list):
        return JsonResponse({"success": False, "error": "Поле costs должно быть списком расходов."}, status=400)
    prepared = []
    for item in items:
        if not isinstance(item, dict):
            return JsonResponse({"success": False, "error": "Каждая настройка расходов должна быть объектом."}, status=400)
        article = str(item.get("article_number") or item.get("article") or "").strip()
        if not article:
            continue
        try:
            values = _parse_cost_values(item)
        except ValidationError as exc:
            return JsonResponse({"success": False, "error": exc.messages[0]}, status=400)
        prepared.append((article, values))

    saved = []
    for article, values in prepared:
        cost, _ = ProductCost.objects.update_or_create(
            user=request.user,
            article_number=article,
            defaults=values,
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
    total_fields = (
        "revenue",
        "buyouts_sum",
        "cogs",
        "tax",
        "wb_commission",
        "logistics",
        "storage",
        "penalties",
        "paid_acceptance",
        "wb_expenses",
        "ad_cost",
        "gross_profit",
        "profit",
    )
    totals = {field: Decimal("0") for field in total_fields}
    complete = {field: True for field in total_fields}
    for row in stats:
        article = row["article_number_WB"]
        cost = costs.get(article)
        unit_cost = cost.direct_unit_cost if cost else None
        wb_unit_cost = cost.wb_unit_cost if cost else None
        tax_rate = cost.tax_rate if cost else None
        wb_commission_rate = cost.wb_commission_rate if cost else None
        buyouts_num = row.get("buyouts_num")
        buyouts_sum = row.get("buyouts_sum")
        revenue = row.get("revenue")
        ad_cost = row.get("ad_cost")
        cogs = buyouts_num * unit_cost if buyouts_num is not None and unit_cost is not None else None
        tax = buyouts_sum * tax_rate / 100 if buyouts_sum is not None and tax_rate is not None else None
        wb_commission = (
            buyouts_sum * wb_commission_rate / 100
            if buyouts_sum is not None and wb_commission_rate is not None
            else None
        )
        logistics = buyouts_num * cost.logistics_cost if buyouts_num is not None and cost else None
        storage = buyouts_num * cost.storage_cost if buyouts_num is not None and cost else None
        penalties = buyouts_num * cost.penalty_cost if buyouts_num is not None and cost else None
        paid_acceptance = buyouts_num * cost.paid_acceptance_cost if buyouts_num is not None and cost else None
        expense_parts = (wb_commission, logistics, storage, penalties, paid_acceptance)
        wb_expenses = sum(expense_parts, Decimal("0")) if None not in expense_parts else None
        gross_profit = (
            buyouts_sum - cogs - tax - wb_expenses
            if None not in (buyouts_sum, cogs, tax, wb_expenses)
            else None
        )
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
                "wb_unit_cost": wb_unit_cost,
                "full_unit_cost": unit_cost + wb_unit_cost if None not in (unit_cost, wb_unit_cost) else None,
                "cogs": round(cogs, 2) if cogs is not None else None,
                "tax": round(tax, 2) if tax is not None else None,
                "wb_commission": round(wb_commission, 2) if wb_commission is not None else None,
                "logistics": round(logistics, 2) if logistics is not None else None,
                "storage": round(storage, 2) if storage is not None else None,
                "penalties": round(penalties, 2) if penalties is not None else None,
                "paid_acceptance": round(paid_acceptance, 2) if paid_acceptance is not None else None,
                "wb_expenses": round(wb_expenses, 2) if wb_expenses is not None else None,
                "ad_cost": ad_cost,
                "gross_profit": round(gross_profit, 2) if gross_profit is not None else None,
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
            "wb_commission": wb_commission,
            "logistics": logistics,
            "storage": storage,
            "penalties": penalties,
            "paid_acceptance": paid_acceptance,
            "wb_expenses": wb_expenses,
            "ad_cost": ad_cost,
            "gross_profit": gross_profit,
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
    totals["break_even_drr"] = (
        round(totals["gross_profit"] / totals["buyouts_sum"] * 100, 2)
        if totals["gross_profit"] is not None and totals["buyouts_sum"] not in (None, 0)
        else None
    )
    totals["data_quality"] = "estimated" if totals["profit"] is not None else "missing"
    return JsonResponse(json_safe({"success": True, "date_from": date_from, "date_to": date_to, "summary": totals, "rows": rows}))
