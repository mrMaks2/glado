import logging
import hashlib
import json
import uuid
from datetime import timedelta

import requests
from django.core.files.storage import default_storage
from django.db import IntegrityError
from django.utils import timezone

from common.wb_api import WBAPIError, is_demo_token, wb_request
from statistics_app.models import Statics
from .models import ProductCardMediaVersion, ProductCardSnapshot

logger = logging.getLogger("product_cards.services")

PRODUCT_CARDS_LIST_URL = "https://content-api.wildberries.ru/content/v2/get/cards/list"
PRODUCT_CARD_UPDATE_URL = "https://content-api.wildberries.ru/content/v2/cards/update"
PRODUCT_MEDIA_UPLOAD_URL = "https://content-api.wildberries.ru/content/v3/media/file"
PRODUCT_MEDIA_SAVE_URL = "https://content-api.wildberries.ru/content/v3/media/save"

ALLOWED_IMAGE_TYPES = ["image/jpeg", "image/png", "image/bmp", "image/gif", "image/webp"]
ALLOWED_VIDEO_TYPES = ["video/mp4", "video/quicktime"]
MAX_MEDIA_SIZE = 32 * 1024 * 1024
PRODUCT_CARD_HISTORY_DAYS = 30
PRODUCT_CARD_HISTORY_MAX_ROWS = 500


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


def _post_wb_json(url, token_value, payload, *, action, timeout=30, use_cache=False):
    try:
        response = wb_request(
            "POST",
            url,
            token_value,
            json=payload,
            timeout=timeout,
            use_cache=use_cache,
        )
    except WBAPIError as exc:
        logger.warning("WB product cards %s failed: %s %s", action, exc.status_code, exc.payload)
        raise ProductCardAPIError(
            f"WB API вернул ошибку {exc.status_code or ''} при операции: {action}",
            status_code=502,
            detail=exc.payload,
        ) from exc
    except requests.RequestException as exc:
        raise ProductCardAPIError(f"WB API недоступен: {exc}", status_code=502) from exc

    return response or {}


def _first_url(photo):
    if not isinstance(photo, dict):
        return ""
    return next(
        (url for url in photo.values() if isinstance(url, str) and url.startswith("http")),
        "",
    )


def _product_card_media_urls(card):
    """Return one current, renderable URL for every ordered product photo."""
    urls = []
    for photo in (card or {}).get("photos") or []:
        if not isinstance(photo, dict):
            continue

        candidates = []
        storage_key = str(photo.get("s3_key") or "").strip()
        if storage_key:
            try:
                candidates.append(default_storage.url(storage_key))
            except Exception:
                logger.exception("Could not create storage URL for product photo %s", storage_key)

        candidates.extend(
            (
                photo.get("big"),
                photo.get("c516x688"),
                photo.get("square"),
                _first_url(photo),
            )
        )
        url = next(
            (
                candidate
                for candidate in candidates
                if isinstance(candidate, str) and candidate.startswith(("http://", "https://"))
            ),
            "",
        )
        if url:
            urls.append(url)
    return urls


def _compact_string(value):
    if value in (None, ""):
        return ""
    if isinstance(value, bool):
        return "Да" if value else "Нет"
    if isinstance(value, (list, tuple, set)):
        return ", ".join(_compact_string(item) for item in value if item not in (None, ""))
    if isinstance(value, dict):
        return ", ".join(
            f"{key}: {_compact_string(item)}"
            for key, item in value.items()
            if item not in (None, "", [], {})
        )
    return str(value)


def build_product_card_parameters(card):
    dimensions = card.get("dimensions") or {}
    sizes = card.get("sizes") or []
    characteristics = card.get("characteristics") or []

    params = {
        "Артикул WB": _compact_string(card.get("nmID")),
        "Артикул продавца": _compact_string(card.get("vendorCode")),
        "Бренд": _compact_string(card.get("brand")),
        "Название": _compact_string(card.get("title")),
        "Категория": _compact_string(card.get("subjectName")),
        "Описание": _compact_string(card.get("description")),
        "Длина, см": _compact_string(dimensions.get("length")),
        "Ширина, см": _compact_string(dimensions.get("width")),
        "Высота, см": _compact_string(dimensions.get("height")),
        "Вес брутто, кг": _compact_string(dimensions.get("weightBrutto")),
        "Статус КИЗ": _compact_string(card.get("needKiz")),
        "Видео": _compact_string("Есть" if card.get("video") else "Нет"),
    }

    for item in characteristics:
        if not isinstance(item, dict):
            continue
        name = item.get("name") or item.get("charcName") or item.get("id")
        if not name:
            continue
        params[f"Характеристика: {name}"] = _compact_string(item.get("value"))

    for index, size in enumerate(sizes, start=1):
        if not isinstance(size, dict):
            continue
        label = size.get("techSize") or size.get("wbSize") or f"#{index}"
        params[f"Размер {label}: chrtID"] = _compact_string(size.get("chrtID"))
        params[f"Размер {label}: SKU"] = _compact_string(size.get("skus"))

    return {key: value for key, value in params.items() if value not in (None, "")}


def _product_card_fingerprint(parameters, card=None):
    card = card or {}
    media = [
        {
            key: value
            for key, value in photo.items()
            if isinstance(value, str) and value.startswith("http")
        }
        for photo in (card.get("photos") or [])
        if isinstance(photo, dict)
    ]
    payload = json.dumps(
        {
            "parameters": parameters,
            "media": media,
            "video": card.get("video") or "",
        },
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def record_product_card_snapshot(user, token, card):
    nm_id = _compact_string(card.get("nmID"))
    if not nm_id:
        return None

    cutoff = timezone.now() - timedelta(days=PRODUCT_CARD_HISTORY_DAYS)
    ProductCardSnapshot.objects.filter(
        user=user,
        token=token,
        nm_id=nm_id,
        captured_at__lt=cutoff,
    ).delete()

    parameters = build_product_card_parameters(card)
    fingerprint = _product_card_fingerprint(parameters, card)
    defaults = {
        "vendor_code": _compact_string(card.get("vendorCode")),
        "parameters": parameters,
        "data": card,
    }

    latest_snapshot = (
        ProductCardSnapshot.objects.filter(user=user, token=token, nm_id=nm_id)
        .order_by("-captured_at")
        .first()
    )
    if latest_snapshot and latest_snapshot.fingerprint == fingerprint:
        latest_snapshot.vendor_code = defaults["vendor_code"]
        latest_snapshot.parameters = defaults["parameters"]
        latest_snapshot.data = defaults["data"]
        latest_snapshot.save(update_fields=["vendor_code", "parameters", "data"])
        return latest_snapshot

    try:
        snapshot, created = ProductCardSnapshot.objects.get_or_create(
            user=user,
            token=token,
            nm_id=nm_id,
            fingerprint=fingerprint,
            defaults=defaults,
        )
        if not created:
            snapshot.vendor_code = defaults["vendor_code"]
            snapshot.parameters = defaults["parameters"]
            snapshot.data = defaults["data"]
            snapshot.captured_at = timezone.now()
            snapshot.save(update_fields=["vendor_code", "parameters", "data", "captured_at"])
    except IntegrityError:
        snapshot = ProductCardSnapshot.objects.filter(
            user=user,
            token=token,
            nm_id=nm_id,
            fingerprint=fingerprint,
        ).first()
        if snapshot:
            snapshot.vendor_code = defaults["vendor_code"]
            snapshot.parameters = defaults["parameters"]
            snapshot.data = defaults["data"]
            snapshot.captured_at = timezone.now()
            snapshot.save(update_fields=["vendor_code", "parameters", "data", "captured_at"])
    return snapshot


def get_product_card_history(user, token, nm_id, limit=PRODUCT_CARD_HISTORY_MAX_ROWS):
    cutoff = timezone.now() - timedelta(days=PRODUCT_CARD_HISTORY_DAYS)
    snapshots = list(
        ProductCardSnapshot.objects.filter(
            user=user,
            token=token,
            nm_id=str(nm_id),
            captured_at__gte=cutoff,
        )
        .order_by("-captured_at")[:limit]
    )
    snapshots.reverse()

    history = []
    for snapshot in snapshots:
        captured_at = timezone.localtime(snapshot.captured_at)
        history.append(
            {
                "id": snapshot.id,
                "captured_at": captured_at.isoformat(),
                "date_key": captured_at.strftime("%Y-%m-%d"),
                "date_label": captured_at.strftime("%d.%m.%Y"),
                "parameters": snapshot.parameters or {},
                "media": _product_card_media_urls(snapshot.data or {}),
            }
        )
    return history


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
        use_cache=True,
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


def _file_sha256(file):
    digest = hashlib.sha256()
    for chunk in file.chunks():
        digest.update(chunk)
    file.seek(0)
    return digest.hexdigest()


def _cleanup_product_media_history(user, token, nm_id):
    cutoff = timezone.now() - timedelta(days=PRODUCT_CARD_HISTORY_DAYS)
    expired = ProductCardMediaVersion.objects.filter(
        user=user,
        token=token,
        nm_id=str(nm_id),
        created_at__lt=cutoff,
    )
    for version in expired.iterator():
        version.file.delete(save=False)
        version.delete()

    excess_ids = list(
        ProductCardMediaVersion.objects.filter(user=user, token=token, nm_id=str(nm_id))
        .order_by("-created_at")
        .values_list("id", flat=True)[PRODUCT_CARD_HISTORY_MAX_ROWS:]
    )
    if excess_ids:
        for version in ProductCardMediaVersion.objects.filter(id__in=excess_ids).iterator():
            version.file.delete(save=False)
            version.delete()


def _archive_product_media(token, file, nm_id, photo_number):
    storage_key = uuid.uuid4().hex
    version = ProductCardMediaVersion(
        user=token.user,
        token=token,
        nm_id=str(nm_id),
        photo_number=max(1, int(photo_number)),
        storage_key=storage_key,
        original_name=(getattr(file, "name", "") or "")[:255],
        content_type=(getattr(file, "content_type", "") or "")[:120],
        size=getattr(file, "size", 0) or 0,
        sha256=_file_sha256(file),
        status="stored",
    )
    try:
        version.file.save(getattr(file, "name", "") or f"{storage_key}.bin", file, save=False)
        version.save()
    except Exception as exc:
        logger.exception("Could not archive product media for nmID %s", nm_id)
        raise ProductCardAPIError(
            f"Не удалось сохранить исходный медиафайл в хранилище: {exc}",
            status_code=502,
        ) from exc
    finally:
        file.seek(0)

    _cleanup_product_media_history(token.user, token, nm_id)
    return version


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
        normalized_photo_number = max(1, int(photo_number))
    except (TypeError, ValueError) as exc:
        raise ProductCardAPIError("Номер фотографии должен быть целым положительным числом") from exc

    media_version = _archive_product_media(token, file, nm_id, normalized_photo_number)
    try:
        response = requests.post(
            PRODUCT_MEDIA_UPLOAD_URL,
            headers={
                "Authorization": token.wb_api_token,
                "X-Nm-Id": str(nm_id),
                "X-Photo-Number": str(normalized_photo_number),
            },
            files={
                "uploadfile": (
                    getattr(file, "name", "") or "upload.bin",
                    file,
                    getattr(file, "content_type", "") or "application/octet-stream",
                )
            },
            timeout=60,
        )
    except requests.RequestException as exc:
        media_version.status = "failed"
        media_version.error = str(exc)
        media_version.save(update_fields=["status", "error"])
        raise ProductCardAPIError(f"WB API недоступен: {exc}", status_code=502) from exc

    try:
        _raise_for_wb_response(response, "загрузка медиафайла")
        wb_response = _read_json_response(response)
    except ProductCardAPIError as exc:
        media_version.status = "failed"
        media_version.error = str(exc)
        media_version.wb_response = exc.detail if isinstance(exc.detail, (dict, list)) else {"detail": str(exc.detail or "")}
        media_version.save(update_fields=["status", "error", "wb_response"])
        raise

    media_version.status = "uploaded"
    media_version.wb_response = wb_response if isinstance(wb_response, (dict, list)) else {}
    media_version.save(update_fields=["status", "wb_response"])
    return {
        **(wb_response if isinstance(wb_response, dict) else {}),
        "archive": {
            "id": media_version.id,
            "status": media_version.status,
            "sha256": media_version.sha256,
            "created_at": media_version.created_at.isoformat(),
        },
    }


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
