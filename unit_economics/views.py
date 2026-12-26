from decimal import Decimal, InvalidOperation
from itertools import groupby

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.http import JsonResponse
from rest_framework.decorators import api_view, permission_classes

from common.frontend_api import HasUnitEconomicsAccess, json_safe, parse_payload
from common.wb_api import get_accessible_wb_tokens, get_user_wb_token, parse_date_pair
from catalog.services import normalized_article_ids, scope_statistics
from statistics_app.models import Statics
from workspaces.services import ensure_token_role
from workspaces.models import AuditEvent

from .models import ProductCost
from .calculations import aggregate_economics
from .services import CostResolver, economics_for_stat, summary_observations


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
        "token_id": cost.token_id,
        "effective_from": cost.effective_from,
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
    tokens = []
    for candidate in get_accessible_wb_tokens(request.user):
        try:
            ensure_token_role(request.user, candidate, "unit_economics")
        except PermissionDenied:
            continue
        tokens.append(candidate)
    resolver = CostResolver(tokens)
    if request.method == "GET":
        token_id = request.GET.get("token_id")
        if token_id:
            try:
                selected = get_user_wb_token(request.user, token_id)
                ensure_token_role(request.user, selected, "unit_economics")
            except PermissionDenied as exc:
                return JsonResponse({"success": False, "error": str(exc)}, status=403)
            except (ValidationError, ValueError, TypeError) as exc:
                return JsonResponse({"success": False, "error": str(exc)}, status=400)
            tokens = [selected]
        as_of = parse_date(request.GET.get("as_of") or "") or timezone.localdate()
        costs = []
        permitted_legacy = set()
        for token in tokens:
            articles = set(normalized_article_ids(token))
            permitted_legacy.update((token.user_id, article) for article in articles)
            for article in sorted(articles):
                cost = resolver.get(token.id, article, as_of)
                if cost:
                    costs.append({**_serialize_cost(cost), "token_id": token.id, "legacy": cost.token_id is None})
        history = [
            _serialize_cost(cost)
            for versions in resolver.versions.values() for cost in versions
            if cost.token_id in {token.id for token in tokens} or (cost.token_id is None and (cost.user_id, cost.article_number) in permitted_legacy)
        ]
        return JsonResponse(json_safe({"success": True, "costs": costs, "history": history, "as_of": as_of}))

    data = parse_payload(request)
    items = data.get("costs") or []
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, list) or len(items) > 1000:
        return JsonResponse({"success": False, "error": "Поле costs должно содержать до 1000 настроек расходов."}, status=400)
    prepared = []
    try:
        for item in items:
            if not isinstance(item, dict):
                raise ValidationError("Каждая настройка расходов должна быть объектом.")
            article = str(item.get("article_number") or item.get("article") or "").strip()
            if not article or len(article) > 100:
                raise ValidationError("Укажите артикул WB длиной до 100 символов.")
            token_id = item.get("token_id") or data.get("token_id")
            if not token_id and len(tokens) != 1:
                raise ValidationError("Выберите кабинет для сохранения расходов.")
            token = get_user_wb_token(request.user, token_id) if token_id else tokens[0]
            ensure_token_role(request.user, token, "unit_economics")
            if article not in normalized_article_ids(token):
                raise ValidationError(f"Артикул {article} не относится к выбранному кабинету.")
            effective_from = parse_date(str(item.get("effective_from") or data.get("effective_from") or timezone.localdate()))
            if effective_from is None:
                raise ValidationError("Укажите дату начала действия расходов в формате YYYY-MM-DD.")
            prepared.append((token, article, effective_from, _parse_cost_values(item)))
    except PermissionDenied as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=403)
    except (ValidationError, ValueError, TypeError) as exc:
        message = exc.messages[0] if isinstance(exc, ValidationError) else "Некорректный кабинет или дата расходов."
        return JsonResponse({"success": False, "error": message}, status=400)

    saved = []
    with transaction.atomic():
        for token, article, effective_from, values in prepared:
            cost, _ = ProductCost.objects.update_or_create(
                token=token, article_number=article, effective_from=effective_from,
                defaults={**values, "user": token.user},
            )
            if hasattr(token, "cabinet"):
                AuditEvent.objects.create(workspace=token.cabinet.workspace, actor=request.user,
                    action="product_cost_updated", entity_type="product", entity_id=article,
                    reason="Сохранена версия расходов товара.", after=json_safe(_serialize_cost(cost)))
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
        queryset = scope_statistics(queryset, get_accessible_wb_tokens(request.user))
    if articles:
        queryset = queryset.filter(article_number_WB__in=articles)
    elif token_articles == []:
        queryset = queryset.none()

    tokens = [token] if token_id else list(get_accessible_wb_tokens(request.user))
    resolver = CostResolver(tokens)
    # Keep only one SKU's days in memory even for an annual report.
    ordered = summary_observations(queryset, resolver, date_from, date_to)
    rows = []
    for (owner, article), daily in groupby(ordered, key=lambda s: (s.token_id, s.article_number_WB)):
        first = next(daily)
        group = {"article": article, "token_id": owner, "product_name": first.product_name}
        days = [economics_for_stat(first, resolver)]
        days.extend(economics_for_stat(stat, resolver) for stat in daily)
        metrics = aggregate_economics(days)
        for field in ("unit_cost", "wb_unit_cost", "full_unit_cost"):
            values = {day[field] for day in days}
            metrics[field] = values.pop() if len(values) == 1 else None
        rows.append({**group, **metrics})
    totals = aggregate_economics(rows)
    return JsonResponse(json_safe({"success": True, "date_from": date_from, "date_to": date_to, "summary": totals, "rows": rows}))
