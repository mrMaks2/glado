import logging

import requests

from common.wb_api import is_demo_token
from statistics_app.models import Statics

logger = logging.getLogger("product_cards.services")

PRODUCT_CARDS_LIST_URL = "https://content-api.wildberries.ru/content/v2/get/cards/list"
PRODUCT_CARD_UPDATE_URL = "https://content-api.wildberries.ru/content/v2/cards/update"
PRODUCT_MEDIA_UPLOAD_URL = "https://content-api.wildberries.ru/content/v3/media/file"
PRODUCT_MEDIA_SAVE_URL = "https://content-api.wildberries.ru/content/v3/media/save"

ALLOWED_IMAGE_TYPES = ["image/jpeg", "image/png", "image/bmp", "image/gif", "image/webp"]
ALLOWED_VIDEO_TYPES = ["video/mp4", "video/quicktime"]
MAX_MEDIA_SIZE = 32 * 1024 * 1024


class ProductCardAPIError(Exception):
    def __init__(self, message, status_code=400, detail=None):
        self.status_code = status_code
        self.detail = detail
        super().__init__(message)


def _response_detail(response):
    try:
        return response.json()
    except ValueError:
        return response.text


def _raise_for_wb_response(response, action):
    if response.status_code == 200:
        return

    detail = _response_detail(response)
    logger.warning("WB product cards %s failed: %s %s", action, response.status_code, detail)
    raise ProductCardAPIError(
        f"WB API вернул ошибку {response.status_code} при операции: {action}",
        status_code=502,
        detail=detail,
    )


def _read_json_response(response):
    if not response.content:
        return {}
    try:
        return response.json()
    except ValueError as exc:
        raise ProductCardAPIError("WB API вернул не JSON ответ", status_code=502) from exc


def _post_wb_json(url, token_value, payload, *, action, timeout=30):
    try:
        response = requests.post(
            url,
            headers={"Authorization": token_value, "Content-Type": "application/json"},
            json=payload,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise ProductCardAPIError(f"WB API недоступен: {exc}", status_code=502) from exc

    _raise_for_wb_response(response, action)
    return _read_json_response(response)


def _first_url(photo):
    if not isinstance(photo, dict):
        return ""
    return next(
        (url for url in photo.values() if isinstance(url, str) and url.startswith("http")),
        "",
    )


def _choose_card(cards, query):
    query = str(query or "").strip().lower()
    for card in cards:
        if str(card.get("nmID") or "").lower() == query:
            return card
        if str(card.get("vendorCode") or "").lower() == query:
            return card
    return cards[0] if cards else None


def _demo_card_from_stats(user, token, article):
    row = (
        Statics.objects.filter(user=user, token=token, article_number_WB=str(article))
        .order_by("-date")
        .first()
    )
    if not row:
        row = Statics.objects.filter(user=user, article_number_WB=str(article)).order_by("-date").first()

    article_text = str(article or (row.article_number_WB if row else "") or "").strip() or "1001001"
    try:
        nm_id = int(article_text)
    except ValueError:
        nm_id = 1001001

    product_name = (row.product_name if row else "") or f"Демо-товар {article_text}"
    vendor_code = (row.article_number_seller if row else "") or f"demo-{article_text}"
    img_url = (row.img_url if row else "") or ""
    photos = [{"big": img_url, "c516x688": img_url, "square": img_url}] if img_url else []

    return {
        "nmID": nm_id,
        "imtID": nm_id * 10,
        "nmUUID": f"demo-{nm_id}",
        "subjectName": "Демо-категория",
        "vendorCode": vendor_code,
        "brand": "GlaDO Demo",
        "title": product_name,
        "description": "Демо-карточка собрана из локальных данных пользователя. Для реального обновления подключите WB токен с правом Content Read and Write.",
        "dimensions": {
            "length": 30,
            "width": 20,
            "height": 10,
            "weightBrutto": 0.5,
        },
        "characteristics": [
            {"id": 1, "name": "Материал", "value": ["пластик"]},
            {"id": 2, "name": "Комплектация", "value": ["1 шт"]},
            {"id": 3, "name": "Назначение", "value": ["демонстрация"]},
        ],
        "sizes": [
            {
                "chrtID": nm_id * 100,
                "techSize": "0",
                "wbSize": "",
                "skus": [f"{nm_id}0001"],
            }
        ],
        "photos": photos,
        "video": "",
        "needKiz": False,
        "source": "demo",
    }


def fetch_product_card(user, token, article):
    article = str(article or "").strip()
    if not article:
        raise ProductCardAPIError("Введите артикул товара")

    if is_demo_token(token):
        return _demo_card_from_stats(user, token, article)

    payload = {
        "settings": {
            "filter": {
                "textSearch": article,
                "withPhoto": -1,
            }
        }
    }
    response = _post_wb_json(
        PRODUCT_CARDS_LIST_URL,
        token.wb_api_token,
        payload,
        action="получение карточки товара",
    )
    cards = response.get("cards", []) if isinstance(response, dict) else []
    card = _choose_card(cards, article)
    if not card:
        raise ProductCardAPIError("Карточка товара не найдена", status_code=404)
    return card


def update_product_card(token, data):
    if is_demo_token(token):
        return {"demo": True}

    update_data = [
        {
            "nmID": data.get("nmID"),
            "vendorCode": data.get("vendorCode"),
            "brand": data.get("brand", ""),
            "title": data.get("title", ""),
            "description": data.get("description", ""),
            "dimensions": data.get("dimensions", {}),
            "characteristics": data.get("characteristics", []),
            "sizes": data.get("sizes", []),
        }
    ]
    return _post_wb_json(
        PRODUCT_CARD_UPDATE_URL,
        token.wb_api_token,
        update_data,
        action="обновление карточки товара",
    )


def upload_product_media(token, file, nm_id, photo_number):
    if not file:
        raise ProductCardAPIError("Файл не найден")
    if file.size > MAX_MEDIA_SIZE:
        raise ProductCardAPIError("Размер файла превышает 32 МБ")
    if file.content_type not in ALLOWED_IMAGE_TYPES + ALLOWED_VIDEO_TYPES:
        raise ProductCardAPIError("Неподдерживаемый формат файла")

    if is_demo_token(token):
        return {"demo": True}

    try:
        response = requests.post(
            PRODUCT_MEDIA_UPLOAD_URL,
            headers={
                "Authorization": token.wb_api_token,
                "X-Nm-Id": str(nm_id),
                "X-Photo-Number": str(photo_number),
            },
            files={"uploadfile": (file.name, file, file.content_type)},
            timeout=60,
        )
    except requests.RequestException as exc:
        raise ProductCardAPIError(f"WB API недоступен: {exc}", status_code=502) from exc

    _raise_for_wb_response(response, "загрузка медиафайла")
    return _read_json_response(response)


def reorder_product_images(user, token, nm_id, new_order):
    if not isinstance(new_order, list):
        raise ProductCardAPIError("Некорректный порядок изображений")

    if is_demo_token(token):
        return {"demo": True, "count": len(new_order)}

    card = fetch_product_card(user, token, nm_id)
    photos = card.get("photos", [])
    if len(photos) <= 1:
        raise ProductCardAPIError("Недостаточно изображений для изменения порядка")
    if len(new_order) != len(photos):
        raise ProductCardAPIError(f"Несоответствие количества изображений: было {len(photos)}, передано {len(new_order)}")

    image_urls = []
    seen_urls = set()
    for item in new_order:
        try:
            old_index = int(item["oldIndex"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ProductCardAPIError("Некорректный индекс изображения") from exc
        if old_index < 0 or old_index >= len(photos):
            raise ProductCardAPIError(f"Некорректный индекс изображения: {old_index}")

        image_url = photos[old_index].get("big") or _first_url(photos[old_index])
        if not image_url:
            raise ProductCardAPIError(f"Не удалось получить ссылку для изображения {old_index}")
        if image_url not in seen_urls:
            image_urls.append(image_url)
            seen_urls.add(image_url)

    if not image_urls:
        raise ProductCardAPIError("Не осталось изображений для сохранения")

    try:
        nm_id_value = int(nm_id)
    except (TypeError, ValueError) as exc:
        raise ProductCardAPIError("Артикул WB должен быть числом") from exc

    return _post_wb_json(
        PRODUCT_MEDIA_SAVE_URL,
        token.wb_api_token,
        {"nmId": nm_id_value, "data": image_urls},
        action="сохранение порядка медиафайлов",
        timeout=30,
    )
