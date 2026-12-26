import copy
import logging
import hashlib
from common.wb_transport import require_effect
import json
import mimetypes
import uuid
from datetime import timedelta
from pathlib import PurePosixPath
from tempfile import SpooledTemporaryFile
from urllib.parse import unquote, urlparse

import requests
from common.wb_transport import simulator_url, wb_download_url, wb_transport_url
from django.conf import settings
from django.core.files import File
from django.core.files.storage import default_storage
from django.db import IntegrityError
from django.utils import timezone

from common.wb_api import (
    WBAPIError,
    acquire_wb_api_slot,
    is_demo_token,
    observe_wb_api_response,
    wb_authorization_headers,
    wb_request,
)
from statistics_app.models import Statics
from .models import ProductCardMediaVersion, ProductCardSnapshot

logger = logging.getLogger("product_cards.services")

PRODUCT_CARDS_LIST_URL = "https://content-api.wildberries.ru/content/v2/get/cards/list"
PRODUCT_CARD_UPDATE_URL = "https://content-api.wildberries.ru/content/v2/cards/update"
PRODUCT_MEDIA_UPLOAD_URL = "https://content-api.wildberries.ru/content/v3/media/file"
PRODUCT_MEDIA_SAVE_URL = "https://content-api.wildberries.ru/content/v3/media/save"

ALLOWED_IMAGE_TYPES = ["image/jpeg", "image/png", "image/bmp", "image/gif", "image/webp"]
ALLOWED_VIDEO_TYPES = ["video/mp4", "video/quicktime"]
MAX_IMAGE_SIZE = 32 * 1024 * 1024
MAX_VIDEO_SIZE = 50 * 1024 * 1024
REMOTE_MEDIA_CHUNK_SIZE = 1024 * 1024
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


def _storage_key_from_url(value):
    """Extract our S3 object key from a legacy pre-signed media URL."""
    if not isinstance(value, str) or not value.startswith(("http://", "https://")):
        return ""

    bucket_name = str(getattr(settings, "AWS_STORAGE_BUCKET_NAME", "") or "").strip()
    endpoint_url = str(getattr(settings, "AWS_S3_ENDPOINT_URL", "") or "").strip()
    endpoint_host = (urlparse(endpoint_url).hostname or "").lower()
    custom_host = str(getattr(settings, "AWS_S3_CUSTOM_DOMAIN", "") or "").strip().lower()
    parsed = urlparse(value)
    hostname = (parsed.hostname or "").lower()
    path = unquote(parsed.path.lstrip("/"))

    storage_key = ""
    if custom_host and hostname == custom_host:
        storage_key = path
    elif bucket_name and endpoint_host and hostname == endpoint_host:
        prefix = f"{bucket_name}/"
        if path.startswith(prefix):
            storage_key = path[len(prefix) :]
    elif bucket_name and endpoint_host and hostname == f"{bucket_name}.{endpoint_host}":
        storage_key = path

    # Never turn an arbitrary external URL into access to another storage key.
    return storage_key if storage_key.startswith("product-cards/") else ""


def _fresh_storage_url(storage_key, *, content_type=""):
    if not storage_key:
        return ""
    try:
        if content_type:
            try:
                return default_storage.url(
                    storage_key,
                    parameters={
                        "ResponseContentType": content_type,
                        "ResponseContentDisposition": "inline",
                    },
                )
            except TypeError:
                # FileSystemStorage and some custom backends do not accept
                # S3 response parameters.
                pass
        return default_storage.url(storage_key)
    except Exception:
        logger.exception("Could not create storage URL for product media %s", storage_key)
        return ""


def _renderable_media_url(candidates, storage_key="", *, content_type=""):
    fresh_url = _fresh_storage_url(
        str(storage_key or "").strip(),
        content_type=content_type,
    )
    if fresh_url:
        return fresh_url

    for candidate in candidates:
        if not isinstance(candidate, str) or not candidate.startswith(("http://", "https://")):
            continue
        legacy_storage_key = _storage_key_from_url(candidate)
        if legacy_storage_key:
            return _fresh_storage_url(legacy_storage_key, content_type=content_type) or candidate
        return candidate
    return ""


def _product_card_media_urls(card):
    """Return one current, renderable URL for every ordered product photo."""
    urls = []
    for photo in (card or {}).get("photos") or []:
        if not isinstance(photo, dict):
            continue

        url = _renderable_media_url(
            (
                photo.get("big"),
                photo.get("c516x688"),
                photo.get("square"),
                _first_url(photo),
            ),
            storage_key=photo.get("s3_key"),
        )
        if url:
            urls.append(url)
    return urls


def _video_content_type(storage_key, preferred=""):
    normalized = str(preferred or "").split(";", 1)[0].strip().lower()
    if normalized in ALLOWED_VIDEO_TYPES:
        return normalized
    guessed, _ = mimetypes.guess_type(str(storage_key or ""))
    return guessed if guessed in ALLOWED_VIDEO_TYPES else "video/mp4"


def _product_card_video_url(card, archived_version=None):
    card = card or {}
    video = card.get("video")
    if isinstance(video, dict):
        candidates = (video.get("url"), video.get("src"), _first_url(video))
    else:
        candidates = (video,)

    storage_key = str(card.get("video_s3_key") or "").strip()
    archived_file = getattr(archived_version, "file", None)
    if not storage_key and archived_file:
        storage_key = str(getattr(archived_file, "name", "") or "").strip()
    archived_content_type = getattr(archived_version, "content_type", "")

    return _renderable_media_url(
        candidates,
        storage_key=storage_key,
        content_type=_video_content_type(storage_key, archived_content_type),
    )


def _product_card_video_identity(card):
    card = card or {}
    video = card.get("video")
    if isinstance(video, dict):
        source_url = video.get("source_url") or video.get("url") or video.get("src") or _first_url(video)
    else:
        source_url = video
    if isinstance(source_url, str) and source_url.startswith(("http://", "https://")):
        return source_url
    storage_key = str(card.get("video_s3_key") or "").strip()
    return f"s3:{storage_key}" if storage_key else ""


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

    snapshot_data = copy.deepcopy(card)
    video_url = _product_card_video_identity(snapshot_data)
    if video_url.startswith(("http://", "https://")) and not snapshot_data.get("video_s3_key"):
        try:
            video_version = _archive_remote_product_video(token, nm_id, video_url)
        except ProductCardAPIError as exc:
            logger.warning("Could not archive product video for nmID %s: %s", nm_id, exc)
        else:
            snapshot_data["video_s3_key"] = video_version.file.name

    cutoff = timezone.now() - timedelta(days=PRODUCT_CARD_HISTORY_DAYS)
    ProductCardSnapshot.objects.filter(
        user=user,
        token=token,
        nm_id=nm_id,
        captured_at__lt=cutoff,
    ).delete()

    parameters = build_product_card_parameters(snapshot_data)
    fingerprint = _product_card_fingerprint(parameters, snapshot_data)
    defaults = {
        "vendor_code": _compact_string(snapshot_data.get("vendorCode")),
        "parameters": parameters,
        "data": snapshot_data,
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
        .order_by("-captured_at", "-id")[:limit]
    )
    snapshots.reverse()

    archived_videos = {}
    video_versions = (
        ProductCardMediaVersion.objects.filter(
            user=user,
            token=token,
            nm_id=str(nm_id),
            media_type="video",
        )
        .exclude(file="")
        .exclude(source_url="")
        .order_by("-created_at", "-id")
    )
    for version in video_versions:
        archived_videos.setdefault(version.source_url, version)

    history = []
    for snapshot in snapshots:
        captured_at = timezone.localtime(snapshot.captured_at)
        snapshot_data = snapshot.data or {}
        video_identity = _product_card_video_identity(snapshot_data)
        history.append(
            {
                "id": snapshot.id,
                "captured_at": captured_at.isoformat(),
                "date_key": captured_at.strftime("%Y-%m-%d"),
                "date_label": captured_at.strftime("%d.%m.%Y"),
                "parameters": snapshot.parameters or {},
                "media": _product_card_media_urls(snapshot_data),
                "video": _product_card_video_url(
                    snapshot_data,
                    archived_version=archived_videos.get(video_identity),
                ),
                "video_identity": video_identity,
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


EDITABLE_CARD_FIELDS = (
    "vendorCode", "brand", "title", "description", "dimensions", "characteristics", "sizes",
)


def card_edit_version(card):
    values = {key: card.get(key) for key in ("nmID", *EDITABLE_CARD_FIELDS, "photos", "video")}
    return hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":"), default=str).encode()).hexdigest()


def fetch_product_card(user, token, article, *, fresh=False):
    article = str(article or "").strip()
    if not article:
        raise ProductCardAPIError("Введите артикул товара")

    if is_demo_token(token):
        card = _demo_card_from_stats(user, token, article)
        return {**card, "_glado_version": card_edit_version(card)}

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
        use_cache=not fresh,
        action="получение карточки товара",
    )
    cards = response.get("cards", []) if isinstance(response, dict) else []
    card = _choose_card(cards, article)
    if not card:
        raise ProductCardAPIError("Карточка товара не найдена", status_code=404)
    return {**card, "_glado_version": card_edit_version(card)}


def update_product_card(token, data):
    require_effect("card_text")
    if not isinstance(data, dict) or not str(data.get("nmID") or "").isdigit():
        raise ProductCardAPIError("Укажите числовой артикул WB")
    if not data.get("expected_version"):
        raise ProductCardAPIError("Загрузите карточку заново: нужна версия исходных данных", status_code=409)
    current = fetch_product_card(token.user, token, data["nmID"], fresh=True)
    if data["expected_version"] != card_edit_version(current):
        raise ProductCardAPIError("Карточка изменилась после загрузки. Сравните изменения и повторите редактирование.", status_code=409)
    merged = {key: copy.deepcopy(current.get(key)) for key in EDITABLE_CARD_FIELDS}
    merged.update({key: copy.deepcopy(data[key]) for key in EDITABLE_CARD_FIELDS if key in data})
    if merged["vendorCode"] != current.get("vendorCode"):
        raise ProductCardAPIError("Артикул продавца нельзя менять через это редактирование")
    for key, kind in (("dimensions", dict), ("characteristics", list), ("sizes", list)):
        if not isinstance(merged[key], kind):
            raise ProductCardAPIError(f"Не удалось подтвердить структуру поля {key}; загрузите карточку заново")
    if not merged["sizes"]:
        raise ProductCardAPIError("Нельзя отправить карточку без существующих размеров/вариантов")
    if is_demo_token(token):
        return {"demo": True, "status": "preview", "verification_required": False}

    update_data = [
        {
            "nmID": data.get("nmID"),
            **merged,
        }
    ]
    result = _post_wb_json(
        PRODUCT_CARD_UPDATE_URL,
        token.wb_api_token,
        update_data,
        action="обновление карточки товара",
    )
    return {"response": result, "status": "pending_confirmation", "verification_required": True}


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


def _archive_product_media(
    token,
    file,
    nm_id,
    photo_number,
    *,
    media_type="photo",
    source_url="",
):
    storage_key = uuid.uuid4().hex
    version = ProductCardMediaVersion(
        user=token.user,
        token=token,
        nm_id=str(nm_id),
        media_type=media_type,
        photo_number=max(1, int(photo_number)),
        storage_key=storage_key,
        original_name=(getattr(file, "name", "") or "")[:255],
        content_type=(getattr(file, "content_type", "") or "")[:120],
        size=getattr(file, "size", 0) or 0,
        sha256=_file_sha256(file),
        source_url=str(source_url or "")[:2048],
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


def _remote_video_filename(video_url, content_type):
    filename = PurePosixPath(urlparse(video_url).path).name
    extension = PurePosixPath(filename).suffix.lower()
    if extension not in (".mp4", ".mov"):
        extension = ".mov" if content_type == "video/quicktime" else ".mp4"
        filename = f"video-{uuid.uuid4().hex}{extension}"
    return filename[:255]


def _archive_remote_product_video(token, nm_id, video_url):
    existing = (
        ProductCardMediaVersion.objects.filter(
            user=token.user,
            token=token,
            nm_id=str(nm_id),
            media_type="video",
            source_url=video_url,
        )
        .exclude(file="")
        .order_by("-created_at")
        .first()
    )
    if existing:
        return existing

    response = None
    try:
        response = requests.get(wb_download_url(video_url), stream=True, timeout=(10, 60),
                                **({"allow_redirects": False} if simulator_url() else {}))
        response.raise_for_status()
    except requests.RequestException as exc:
        if response is not None:
            response.close()
        raise ProductCardAPIError(
            f"Не удалось скачать видео для сохранения в хранилище: {exc}",
            status_code=502,
        ) from exc

    content_type = str(response.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    filename = _remote_video_filename(video_url, content_type)
    extension = PurePosixPath(filename).suffix.lower()
    generic_content_types = ("", "application/octet-stream", "binary/octet-stream")
    if content_type not in ALLOWED_VIDEO_TYPES and not (
        content_type in generic_content_types and extension in (".mp4", ".mov")
    ):
        response.close()
        raise ProductCardAPIError("Удалённый файл не является поддерживаемым видео", status_code=502)

    try:
        content_length = int(response.headers.get("Content-Length") or 0)
    except (TypeError, ValueError):
        content_length = 0
    if content_length > MAX_VIDEO_SIZE:
        response.close()
        raise ProductCardAPIError("Размер видео превышает 50 МБ", status_code=502)

    temporary_file = SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b")
    try:
        downloaded_size = 0
        for chunk in response.iter_content(chunk_size=REMOTE_MEDIA_CHUNK_SIZE):
            if not chunk:
                continue
            downloaded_size += len(chunk)
            if downloaded_size > MAX_VIDEO_SIZE:
                raise ProductCardAPIError("Размер видео превышает 50 МБ", status_code=502)
            temporary_file.write(chunk)
        temporary_file.seek(0)

        django_file = File(temporary_file, name=filename)
        django_file.content_type = content_type or (
            "video/quicktime" if extension == ".mov" else "video/mp4"
        )
        version = _archive_product_media(
            token,
            django_file,
            nm_id,
            1,
            media_type="video",
            source_url=video_url,
        )
        version.wb_response = {"archived_from": "product_card_snapshot"}
        version.save(update_fields=["wb_response"])
        return version
    except requests.RequestException as exc:
        raise ProductCardAPIError(
            f"Не удалось скачать видео для сохранения в хранилище: {exc}",
            status_code=502,
        ) from exc
    finally:
        response.close()
        temporary_file.close()


def upload_product_media(token, file, nm_id, photo_number):
    require_effect("media_upload")
    if not file:
        raise ProductCardAPIError("Файл не найден")
    content_type = str(getattr(file, "content_type", "") or "").split(";", 1)[0].strip().lower()
    if content_type not in ALLOWED_IMAGE_TYPES + ALLOWED_VIDEO_TYPES:
        raise ProductCardAPIError("Неподдерживаемый формат файла")

    media_type = "video" if content_type in ALLOWED_VIDEO_TYPES else "photo"
    size_limit = MAX_VIDEO_SIZE if media_type == "video" else MAX_IMAGE_SIZE
    if file.size > size_limit:
        limit_mb = size_limit // (1024 * 1024)
        raise ProductCardAPIError(f"Размер файла превышает {limit_mb} МБ")

    try:
        normalized_photo_number = 1 if media_type == "video" else max(1, int(photo_number))
    except (TypeError, ValueError) as exc:
        raise ProductCardAPIError("Номер фотографии должен быть целым положительным числом") from exc

    media_version = _archive_product_media(
        token,
        file,
        nm_id,
        normalized_photo_number,
        media_type=media_type,
    )
    if is_demo_token(token):
        media_version.wb_response = {"demo": True, "wb_called": False}
        media_version.save(update_fields=["wb_response"])
        return {
            "demo": True,
            "archive": {
                "id": media_version.id,
                "media_type": media_version.media_type,
                "status": media_version.status,
                "sha256": media_version.sha256,
                "created_at": media_version.created_at.isoformat(),
            },
        }

    try:
        acquire_wb_api_slot(PRODUCT_MEDIA_UPLOAD_URL, token.wb_api_token)
        response = requests.post(
            wb_transport_url(PRODUCT_MEDIA_UPLOAD_URL, token.wb_api_token),
            headers=wb_authorization_headers(
                token.wb_api_token,
                {
                    "X-Nm-Id": str(nm_id),
                    "X-Photo-Number": str(normalized_photo_number),
                },
            ),
            files={
                "uploadfile": (
                    getattr(file, "name", "") or "upload.bin",
                    file,
                    getattr(file, "content_type", "") or "application/octet-stream",
                )
            },
            timeout=60,
            **({"allow_redirects": False} if simulator_url() else {}),
        )
        observe_wb_api_response(
            PRODUCT_MEDIA_UPLOAD_URL,
            token.wb_api_token,
            response.headers,
            response.status_code,
        )
    except (requests.RequestException, WBAPIError) as exc:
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
            "media_type": media_version.media_type,
            "status": media_version.status,
            "sha256": media_version.sha256,
            "created_at": media_version.created_at.isoformat(),
        },
    }


def reorder_product_images(user, token, nm_id, new_order):
    require_effect("photo_order")
    if not isinstance(new_order, list):
        raise ProductCardAPIError("Некорректный порядок изображений")

    if is_demo_token(token):
        return {"demo": True, "count": len(new_order)}

    card = fetch_product_card(user, token, nm_id, fresh=True)
    photos = card.get("photos", [])
    if len(photos) <= 1:
        raise ProductCardAPIError("Недостаточно изображений для изменения порядка")
    if len(new_order) != len(photos):
        raise ProductCardAPIError(f"Несоответствие количества изображений: было {len(photos)}, передано {len(new_order)}")

    image_urls = []
    seen_indexes = set()
    for item in new_order:
        try:
            old_index = int(item["oldIndex"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ProductCardAPIError("Некорректный индекс изображения") from exc
        if old_index < 0 or old_index >= len(photos):
            raise ProductCardAPIError(f"Некорректный индекс изображения: {old_index}")
        if old_index in seen_indexes:
            raise ProductCardAPIError("Порядок должен содержать каждое изображение ровно один раз")
        seen_indexes.add(old_index)

        image_url = photos[old_index].get("big") or _first_url(photos[old_index])
        if not image_url:
            raise ProductCardAPIError(f"Не удалось получить ссылку для изображения {old_index}")
        image_urls.append(image_url)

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
