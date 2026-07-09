from django.db.models import Sum
from django.http import JsonResponse
from rest_framework.decorators import api_view, permission_classes

from common.frontend_api import HasPremiumAccess, json_safe, parse_payload
from common.wb_api import WBAPIError, get_user_wb_token, is_demo_token, number, wb_request
from statistics_app.models import Statics


GOODS_PRICES_URL = "https://discounts-prices-api.wildberries.ru/api/v2/list/goods/filter"


def _local_prices(user):
    rows = (
        Statics.objects.filter(user=user)
        .values("article_number_WB", "product_name")
        .annotate(revenue=Sum("total_sum_orders"), orders=Sum("total_num_orders"))
        .order_by("article_number_WB")
    )
    result = []
    for row in rows:
        orders = row.get("orders") or 0
        price = (row.get("revenue") or 0) / orders if orders else 0
        result.append(
            {
                "article": row["article_number_WB"],
                "product_name": row["product_name"],
                "price": round(price, 2),
                "discount": 0,
                "discounted_price": round(price, 2),
                "status": "Расчет по локальной статистике",
            }
        )
    return result


@api_view(["POST"])
@permission_classes([HasPremiumAccess])
def prices_overview_api(request):
    data = parse_payload(request)
    try:
        token = get_user_wb_token(request.user, data.get("token_id"))
    except Exception as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)

    rows = []
    source = "local_stats"
    external_error = None
    if not is_demo_token(token):
        try:
            response = wb_request(
                "GET",
                GOODS_PRICES_URL,
                token.wb_api_token,
                params={"limit": 1000, "offset": 0},
            )
            data_block = response.get("data", {}) if isinstance(response, dict) else {}
            goods = data_block.get("listGoods") or data_block.get("goods") or []
            for good in goods:
                sizes = good.get("sizes") or [{}]
                first_size = sizes[0] if sizes else {}
                price = number(first_size.get("price") or good.get("price"))
                discounted_price = number(first_size.get("discountedPrice") or good.get("discountedPrice"))
                discount = number(good.get("discount"))
                rows.append(
                    {
                        "article": good.get("nmID") or good.get("nmId"),
                        "product_name": good.get("vendorCode") or "",
                        "price": price,
                        "discount": discount,
                        "discounted_price": discounted_price,
                        "status": "WB",
                    }
                )
            source = "wb_prices"
        except WBAPIError as exc:
            external_error = str(exc)

    if not rows:
        rows = _local_prices(request.user)

    alerts = []
    for row in rows:
        if number(row.get("discount")) >= 60:
            alerts.append({"article": row.get("article"), "level": "warning", "text": "Высокая скидка, проверьте маржинальность"})
        if not number(row.get("discounted_price") or row.get("price")):
            alerts.append({"article": row.get("article"), "level": "danger", "text": "Не найдена цена"})

    return JsonResponse(json_safe({"success": True, "source": source, "external_error": external_error, "rows": rows[:1000], "alerts": alerts}))

