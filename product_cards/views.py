import json
import logging

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST

from common.frontend_api import is_premium_user, json_safe
from common.wb_api import get_user_wb_token

from .forms import ProductCardForm
from .services import (
    ProductCardAPIError,
    fetch_product_card,
    get_product_card_history,
    record_product_card_snapshot,
    reorder_product_images,
    update_product_card as update_wb_product_card,
    upload_product_media,
)

logger = logging.getLogger("product_cards.views")


def _json_error(message, status=400, detail=None):
    payload = {"success": False, "message": message, "error": message}
    if detail is not None:
        payload["detail"] = detail
    return JsonResponse(payload, status=status)


def _require_premium(request):
    if not is_premium_user(request.user):
        raise ProductCardAPIError("Для доступа нужна активная подписка", status_code=403)


def _get_user_token(request, raw_token_id):
    if not raw_token_id:
        raise ProductCardAPIError("Выберите кабинет (WB токен)")
    try:
        return get_user_wb_token(request.user, raw_token_id)
    except ValidationError as exc:
        message = exc.messages[0] if getattr(exc, "messages", None) else str(exc)
        raise ProductCardAPIError(message) from exc


def _handle_api_error(exc):
    logger.warning("Product cards API error: %s", exc, exc_info=exc.status_code >= 500)
    return _json_error(str(exc), status=exc.status_code, detail=exc.detail)


@login_required
def product_cards(request):
    context = {"form": ProductCardForm(user=request.user)}

    if not is_premium_user(request.user):
        context["error"] = "Для доступа нужна активная подписка"
        return render(request, "product_cards/product_cards.html", context, status=403)

    if request.method == "POST":
        form = ProductCardForm(request.POST, user=request.user)
        context["form"] = form
        if form.is_valid():
            article_number = form.cleaned_data.get("article", "").strip()
            token = form.cleaned_data.get("cabinet")
            try:
                product_card = fetch_product_card(request.user, token, article_number)
                record_product_card_snapshot(request.user, token, product_card)
                context["product_card"] = product_card
                context["product_card_history"] = get_product_card_history(request.user, token, product_card.get("nmID"))
                context["product_data_json"] = json.dumps(json_safe(product_card), ensure_ascii=False)
                context["cabinet"] = str(token.id)
                context["token_name"] = token.token_name
            except ProductCardAPIError as exc:
                context["error"] = str(exc)
        else:
            context["error"] = "Проверьте параметры поиска"

    return render(request, "product_cards/product_cards.html", context)


@login_required
@require_POST
def update_product_card(request):
    try:
        _require_premium(request)
        data = json.loads(request.body.decode("utf-8") or "{}")
        token = _get_user_token(request, data.get("cabinet") or data.get("token_id"))
        result = update_wb_product_card(token, data)
        return JsonResponse(
            {
                "success": True,
                "message": "Карточка товара успешно обновлена",
                "data": json_safe(result),
            }
        )
    except json.JSONDecodeError:
        return _json_error("Некорректный JSON")
    except ProductCardAPIError as exc:
        return _handle_api_error(exc)
    except Exception as exc:
        logger.exception("Unexpected product card update error")
        return _json_error(f"Ошибка: {exc}", status=500)


@login_required
@require_POST
def upload_media_file(request):
    try:
        _require_premium(request)
        file = request.FILES.get("file")
        nm_id = request.POST.get("nmID")
        photo_number = request.POST.get("photoNumber")
        token = _get_user_token(request, request.POST.get("cabinet") or request.POST.get("token_id"))
        result = upload_product_media(token, file, nm_id, photo_number)
        return JsonResponse(
            {
                "success": True,
                "message": "Файл успешно загружен",
                "data": json_safe(result),
            }
        )
    except ProductCardAPIError as exc:
        return _handle_api_error(exc)
    except Exception as exc:
        logger.exception("Unexpected product card media upload error")
        return _json_error(f"Ошибка: {exc}", status=500)


@login_required
@require_POST
def reorder_images(request):
    try:
        _require_premium(request)
        nm_id = request.POST.get("nmID")
        token = _get_user_token(request, request.POST.get("cabinet") or request.POST.get("token_id"))
        new_order = json.loads(request.POST.get("newOrder") or "[]")
        result = reorder_product_images(request.user, token, nm_id, new_order)
        return JsonResponse(
            {
                "success": True,
                "message": f"Порядок {len(new_order)} изображений успешно обновлен",
                "data": json_safe(result),
            }
        )
    except json.JSONDecodeError:
        return _json_error("Некорректный порядок изображений")
    except ProductCardAPIError as exc:
        return _handle_api_error(exc)
    except Exception as exc:
        logger.exception("Unexpected product card reorder error")
        return _json_error(f"Ошибка: {exc}", status=500)
