import hashlib
import ipaddress
import io
from common.wb_transport import wb_operation, require_effect
import json
import math
import mimetypes
import socket
from contextlib import contextmanager
from datetime import datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests
from common.wb_transport import simulator_url, wb_download_url, wb_transport_url
from PIL import Image, UnidentifiedImageError
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Max, Q, Sum
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from accounts.entitlements import plan_limit
from accounts.usage import token_billing_owner
from common.wb_api import (
    get_user_wb_token,
    is_demo_token,
    number,
    observe_wb_api_response,
    reserve_wb_api_slot,
    wb_authorization_headers,
    wb_retry_after,
)

from .models import ABStatSnapshot, ABTest, ABTestInterval, ABTestLog, ABTestVariant


CONTENT_CARDS_URL = "https://content-api.wildberries.ru/content/v2/get/cards/list"
CONTENT_MEDIA_UPLOAD_URL = "https://content-api.wildberries.ru/content/v3/media/file"
CONTENT_MEDIA_SAVE_URL = "https://content-api.wildberries.ru/content/v3/media/save"
PROMOTION_CAMPAIGNS_URL = "https://advert-api.wildberries.ru/api/advert/v3/adverts"
PROMOTION_STATS_URL = "https://advert-api.wildberries.ru/adv/v3/fullstats"

MAX_IMAGE_SIZE = 32 * 1024 * 1024
ALLOWED_IMAGE_FORMATS = {"JPEG", "PNG", "BMP", "GIF", "WEBP"}
DEFAULT_BUSINESS_TIMEZONE = "Europe/Moscow"
PUBLICATION_POLL_SECONDS = 15
NO_ACTIVITY_RETRY_MINUTES = 3
NO_ACTIVITY_MAX_RETRIES = 3
UPLOAD_MAX_ATTEMPTS = 3
PROCESS_LOCK_SECONDS = 120


class ABTestError(Exception):
    def __init__(self, message, *, status_code=400, details=None):
        self.status_code = status_code
        self.details = details
        super().__init__(message)


class ABTestAPIError(ABTestError):
    def __init__(self, message, *, wb_status=None, details=None):
        super().__init__(message, status_code=502, details=details)
        self.wb_status = wb_status


class ABTestRetryLater(ABTestError):
    def __init__(self, message, retry_after=30):
        super().__init__(message, status_code=429)
        self.retry_after = max(1, int(retry_after or 30))


def normalize_ids(value):
    if isinstance(value, (list, tuple, set)):
        values = value
    elif value:
        values = str(value).replace(";", ",").split(",")
    else:
        values = []
    result = []
    seen = set()
    for item in values:
        text = str(item or "").strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def business_timezone(test=None):
    timezone_name = (test.settings if test else {}).get("business_timezone") or DEFAULT_BUSINESS_TIMEZONE
    try:
        return ZoneInfo(timezone_name)
    except (ValueError, KeyError):
        return ZoneInfo(DEFAULT_BUSINESS_TIMEZONE)


def business_now(test=None):
    return timezone.now().astimezone(business_timezone(test))


def business_date(test=None):
    return business_now(test).date()


def percentage(numerator, denominator):
    if not denominator:
        return None
    return round(float(numerator) / float(denominator) * 100, 4)


def decimal_value(value):
    try:
        return Decimal(str(value or 0)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0.00")


def stable_hash(value):
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def retry_after_from_headers(headers):
    return wb_retry_after(headers, default=30)


def acquire_api_slot(token_value, endpoint, timeout):
    wait = reserve_wb_api_slot(endpoint, token_value)
    if wait > 0:
        raise ABTestRetryLater(
            "Ожидание безопасного интервала между запросами Wildberries",
            retry_after=math.ceil(wait),
        )
    return endpoint, token_value


def release_api_slot(slot):
    return None


def log_event(test, action, message, *, level="info", details=None, **fields):
    return ABTestLog.objects.create(
        test=test,
        action=action,
        message=message,
        level=level,
        details=details or {},
        **fields,
    )


def wb_request_logged(
    test,
    method,
    endpoint,
    token_value,
    *,
    params=None,
    json_body=None,
    headers=None,
    files=None,
    expected=(200,),
    timeout=40,
    attempt=1,
):
    request_time = timezone.now()
    safe_details = {"params": params or {}}
    if files:
        safe_details["files"] = [
            getattr(item[1], "name", item[0])
            for item in files.values()
            if isinstance(item, tuple) and len(item) >= 2
        ]
    slot = acquire_api_slot(token_value, endpoint, timeout)
    request_headers = wb_authorization_headers(token_value, headers)
    try:
        response = requests.request(
            method,
            wb_transport_url(endpoint, token_value),
            headers=request_headers,
            params=params,
            json=json_body,
            files=files,
            timeout=timeout,
            **({"allow_redirects": False} if simulator_url() else {}),
        )
    except requests.RequestException as exc:
        release_api_slot(slot)
        response_time = timezone.now()
        log_event(
            test,
            "api_request",
            f"{method} {urlparse(endpoint).path}: сеть недоступна",
            level="error",
            method=method,
            endpoint=endpoint,
            request_time=request_time,
            response_time=response_time,
            attempt=attempt,
            error=str(exc),
            details=safe_details,
        )
        raise ABTestAPIError(f"WB API недоступен: {exc}") from exc
    release_api_slot(slot)
    observe_wb_api_response(endpoint, token_value, response.headers, response.status_code)

    response_time = timezone.now()
    try:
        payload = response.json() if response.content else {}
    except ValueError:
        payload = response.text
    response_hash = stable_hash(payload)
    level = "info" if response.status_code in expected else "error"
    log_event(
        test,
        "api_request",
        f"{method} {urlparse(endpoint).path}: HTTP {response.status_code}",
        level=level,
        method=method,
        endpoint=endpoint,
        request_time=request_time,
        response_time=response_time,
        http_status=response.status_code,
        attempt=attempt,
        error="" if level == "info" else str(payload)[:2000],
        response_hash=response_hash,
        details=safe_details,
    )

    if response.status_code == 429:
        raise ABTestRetryLater(
            "Wildberries временно ограничил частоту запросов",
            retry_after=retry_after_from_headers(response.headers),
        )
    if response.status_code not in expected:
        raise ABTestAPIError(
            f"WB API вернул ошибку {response.status_code}",
            wb_status=response.status_code,
            details=payload,
        )
    if isinstance(payload, dict) and payload.get("error") is True:
        raise ABTestAPIError(
            payload.get("errorText") or "Wildberries не принял запрос",
            wb_status=response.status_code,
            details=payload,
        )
    return payload


def photo_url(photo):
    if isinstance(photo, str):
        return photo
    if not isinstance(photo, dict):
        return ""
    for key in ("big", "c900x1200", "c516x688", "square"):
        value = photo.get(key)
        if isinstance(value, str) and value.startswith(("http://", "https://")):
            return value
    return next(
        (
            value
            for value in photo.values()
            if isinstance(value, str) and value.startswith(("http://", "https://"))
        ),
        "",
    )


def fetch_card(test):
    payload = {
        "settings": {
            "sort": {"ascending": True},
            "cursor": {"limit": 100},
            "filter": {"textSearch": str(test.nm_id), "withPhoto": -1},
        }
    }
    response = wb_request_logged(
        test,
        "POST",
        CONTENT_CARDS_URL,
        test.token.wb_api_token,
        json_body=payload,
        timeout=40,
    )
    cards = response.get("cards") if isinstance(response, dict) else []
    for card in cards or []:
        if str(card.get("nmID") or card.get("nmId") or "") == str(test.nm_id):
            return card
    raise ABTestError(f"Карточка товара {test.nm_id} не найдена", status_code=404)


def card_media_urls(card):
    urls = [photo_url(item) for item in (card.get("photos") or [])]
    return [url for url in urls if url]


def image_dhash(image):
    grayscale = image.convert("L").resize((9, 8))
    pixels = list(grayscale.getdata())
    bits = []
    for row in range(8):
        offset = row * 9
        for column in range(8):
            bits.append(pixels[offset + column] > pixels[offset + column + 1])
    value = 0
    for bit in bits:
        value = (value << 1) | int(bit)
    return f"{value:016x}"


def hash_distance(left, right):
    if not left or not right:
        return 64
    try:
        return (int(left, 16) ^ int(right, 16)).bit_count()
    except (TypeError, ValueError):
        return 64


def ensure_public_image_url(url):
    parsed = urlparse(str(url))
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ABTestError("Ссылка на изображение должна начинаться с http:// или https://")
    if parsed.username or parsed.password:
        raise ABTestError("Ссылка на изображение не должна содержать логин или пароль")
    if simulator_url():
        # Only the explicit sandbox origin is eligible for a private address.
        try:
            wb_download_url(str(url))
        except ValueError as exc:
            raise ABTestError("В симуляторе доступны только изображения тестового сервера") from exc
        return str(url)
    try:
        addresses = {
            item[4][0]
            for item in socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
        }
    except socket.gaierror as exc:
        raise ABTestError("Не удалось определить адрес сервера изображения") from exc
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            raise ABTestError("Некорректный сетевой адрес изображения") from exc
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            raise ABTestError("Ссылка на изображение должна вести на публичный интернет-адрес")
    return str(url)


def inspect_image(url, *, enforce_requirements=True):
    ensure_public_image_url(url)
    try:
        response = requests.get(wb_download_url(url), stream=True, timeout=(15, 45), allow_redirects=not bool(simulator_url()))
        response.raise_for_status()
    except requests.RequestException as exc:
        raise ABTestError(f"Изображение недоступно: {url}") from exc
    for redirect in [*response.history, response]:
        ensure_public_image_url(redirect.url)

    content = bytearray()
    for chunk in response.iter_content(64 * 1024):
        if not chunk:
            continue
        content.extend(chunk)
        if len(content) > MAX_IMAGE_SIZE:
            raise ABTestError("Размер изображения превышает 32 МБ")
    if not content:
        raise ABTestError("Изображение пустое")

    try:
        image = Image.open(io.BytesIO(content))
        image.load()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ABTestError("Ссылка не ведёт на поддерживаемый файл изображения") from exc

    image_format = (image.format or "").upper()
    width, height = image.size
    frames = int(getattr(image, "n_frames", 1) or 1)
    if enforce_requirements:
        if image_format not in ALLOWED_IMAGE_FORMATS:
            raise ABTestError(f"Формат {image_format or 'неизвестен'} не поддерживается Wildberries")
        if width < 700 or height < 900:
            raise ABTestError(f"Минимальное разрешение изображения — 700×900 px, получено {width}×{height}")
        if image_format == "GIF" and frames > 1:
            raise ABTestError("Wildberries принимает только статический GIF")

    return {
        "url": response.url,
        "size": len(content),
        "width": width,
        "height": height,
        "format": image_format,
        "frames": frames,
        "hash": image_dhash(image),
    }


def inspect_uploaded_image(uploaded_file, *, enforce_requirements=True):
    if not uploaded_file:
        raise ABTestError("Выберите файл изображения")
    size = int(getattr(uploaded_file, "size", 0) or 0)
    if size > MAX_IMAGE_SIZE:
        raise ABTestError("Размер изображения превышает 32 МБ")

    try:
        uploaded_file.seek(0)
        content = uploaded_file.read(MAX_IMAGE_SIZE + 1)
        uploaded_file.seek(0)
    except (OSError, ValueError) as exc:
        raise ABTestError("Не удалось прочитать загруженное изображение") from exc
    if len(content) > MAX_IMAGE_SIZE:
        raise ABTestError("Размер изображения превышает 32 МБ")
    if not content:
        raise ABTestError("Загруженное изображение пустое")

    try:
        image = Image.open(io.BytesIO(content))
        image.load()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ABTestError("Файл не является поддерживаемым изображением") from exc

    image_format = (image.format or "").upper()
    width, height = image.size
    frames = int(getattr(image, "n_frames", 1) or 1)
    if enforce_requirements:
        if image_format not in ALLOWED_IMAGE_FORMATS:
            raise ABTestError(f"Формат {image_format or 'неизвестен'} не поддерживается Wildberries")
        if width < 700 or height < 900:
            raise ABTestError(f"Минимальное разрешение изображения — 700×900 px, получено {width}×{height}")
        if image_format == "GIF" and frames > 1:
            raise ABTestError("Wildberries принимает только статический GIF")

    return {
        "size": len(content),
        "width": width,
        "height": height,
        "format": image_format,
        "frames": frames,
        "hash": image_dhash(image),
        "content_hash": hashlib.sha256(content).hexdigest(),
    }


def inspect_variant_image(variant):
    if variant.source_file:
        try:
            with variant.source_file.open("rb") as stored_file:
                return inspect_uploaded_image(stored_file)
        except (OSError, ValueError) as exc:
            raise ABTestError(f"Не удалось открыть сохранённый файл варианта «{variant.name}»") from exc
    if variant.source_url:
        return inspect_image(variant.source_url)
    raise ABTestError(f"У варианта «{variant.name}» отсутствует файл изображения")


def fetch_campaigns(test):
    response = wb_request_logged(
        test,
        "GET",
        PROMOTION_CAMPAIGNS_URL,
        test.token.wb_api_token,
        params={"ids": ",".join(test.campaign_ids)},
        timeout=40,
    )
    if isinstance(response, dict):
        campaigns = response.get("adverts") or []
    elif isinstance(response, list):
        campaigns = response
    else:
        campaigns = []
    return [item for item in campaigns if isinstance(item, dict)]


def campaign_nm_ids(campaign):
    result = set()
    for item in campaign.get("nm_settings") or campaign.get("nmSettings") or []:
        nm_id = item.get("nm_id") or item.get("nmId") or item.get("nmID")
        if nm_id not in (None, ""):
            result.add(str(nm_id))
    for key in ("nms", "nm_ids", "nmIds"):
        for nm_id in campaign.get(key) or []:
            result.add(str(nm_id))
    params = campaign.get("autoParams") or {}
    for nm_id in params.get("nms") or []:
        result.add(str(nm_id))
    for block in campaign.get("unitedParams") or []:
        for nm_id in block.get("nms") or []:
            result.add(str(nm_id))
    return result


def validate_campaigns(test, campaigns):
    requested = set(test.campaign_ids)
    found = {}
    containing = []
    active = []
    for campaign in campaigns:
        campaign_id = str(campaign.get("id") or campaign.get("advertId") or "")
        if not campaign_id:
            continue
        found[campaign_id] = campaign
        if str(test.nm_id) in campaign_nm_ids(campaign):
            containing.append(campaign_id)
            if int(number(campaign.get("status"), 0)) == 9:
                active.append(campaign_id)

    missing = sorted(requested - set(found))
    if missing:
        raise ABTestError(f"Не найдены рекламные кампании: {', '.join(missing)}")
    if not containing:
        raise ABTestError("Товар не найден ни в одной из выбранных рекламных кампаний")
    return {
        "found": sorted(found),
        "containing_nm": containing,
        "active": active,
        "has_active": bool(active),
    }


def fetch_stats_payload(test, target_date):
    date_text = target_date.isoformat()
    response = wb_request_logged(
        test,
        "GET",
        PROMOTION_STATS_URL,
        test.token.wb_api_token,
        params={
            "ids": ",".join(test.campaign_ids),
            "beginDate": date_text,
            "endDate": date_text,
        },
        timeout=60,
    )
    return response if isinstance(response, list) else []


def aggregate_stats(payload, nm_id, target_date):
    target_text = target_date.isoformat()
    totals = {"views": 0, "clicks": 0, "atbs": 0, "orders": 0, "cost": Decimal("0.00")}
    for campaign in payload or []:
        for day in campaign.get("days") or []:
            day_text = str(day.get("date") or "").split("T")[0]
            if day_text != target_text:
                continue
            for app in day.get("apps") or []:
                items = app.get("nms")
                if items is None:
                    items = app.get("nm") or []
                for item in items:
                    if str(item.get("nmId") or item.get("nmID") or "") != str(nm_id):
                        continue
                    totals["views"] += int(number(item.get("views"), 0))
                    totals["clicks"] += int(number(item.get("clicks"), 0))
                    totals["atbs"] += int(number(item.get("atbs"), 0))
                    totals["orders"] += int(number(item.get("orders"), 0))
                    totals["cost"] += decimal_value(item.get("sum"))
    totals["cost"] = totals["cost"].quantize(Decimal("0.01"))
    return totals


def capture_snapshot(test, target_date=None, *, captured_at=None, raw_override=None):
    target_date = target_date or business_date(test)
    captured_at = captured_at or timezone.now()
    if raw_override is None:
        payload = fetch_stats_payload(test, target_date)
        totals = aggregate_stats(payload, test.nm_id, target_date)
    else:
        payload = raw_override
        totals = {"views": 0, "clicks": 0, "atbs": 0, "orders": 0, "cost": Decimal("0.00")}
    snapshot = ABStatSnapshot.objects.create(
        test=test,
        captured_at=captured_at,
        business_date=target_date,
        raw_response=payload,
        **totals,
    )
    test.last_success_at = timezone.now()
    test.save(update_fields=["last_success_at", "updated_at"])
    return snapshot


def transition_test(test, status, *, next_action_at=None, message="", error=""):
    previous = test.status
    test.status = status
    test.state_changed_at = timezone.now()
    test.next_action_at = next_action_at
    test.error = error
    test.save(update_fields=["status", "state_changed_at", "next_action_at", "error", "updated_at"])
    log_event(
        test,
        "state_change",
        message or f"{previous} → {status}",
        level="error" if error else "info",
        details={"from": previous, "to": status},
        error=error,
    )
    return test


def parse_scheduled_at(value):
    if not value:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = parse_datetime(str(value))
    if not parsed:
        raise ABTestError("Некорректная дата запуска")
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, business_timezone())
    return parsed.astimezone(ZoneInfo("UTC"))


def get_token_for_user(user, token_id, label):
    try:
        return get_user_wb_token(user, token_id)
    except ValidationError as exc:
        message = exc.messages[0] if getattr(exc, "messages", None) else str(exc)
        raise ABTestError(f"{label}: {message}") from exc


def normalize_variants(value, variant_files):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ABTestError("Некорректный список тестовых фотографий") from exc
    if not isinstance(value, list):
        raise ABTestError("Передайте список тестовых фотографий")
    files = list(variant_files or [])
    if len(value) < 2 or len(files) < 2:
        raise ABTestError("Для A/B-теста нужны минимум две фотографии")
    if len(value) > 30 or len(files) > 30:
        raise ABTestError("В одном тесте может быть не более 30 фотографий")
    if len(value) != len(files):
        raise ABTestError("Для каждого варианта выберите отдельный файл изображения")

    variants = []
    content_hashes = set()
    for index, (item, uploaded_file) in enumerate(zip(value, files, strict=True)):
        if not isinstance(item, dict):
            raise ABTestError(f"Некорректные данные варианта {index + 1}")
        name = str(item.get("name") or f"Вариант {index + 1}").strip()
        inspected = inspect_uploaded_image(uploaded_file)
        if inspected["content_hash"] in content_hashes:
            raise ABTestError("Тестовые фотографии не должны повторяться")
        content_hashes.add(inspected["content_hash"])
        variants.append(
            {
                "name": name[:120],
                "source_file": uploaded_file,
                "original_filename": str(getattr(uploaded_file, "name", ""))[:255],
                "content_type": str(
                    getattr(uploaded_file, "content_type", "")
                    or mimetypes.guess_type(getattr(uploaded_file, "name", ""))[0]
                    or ""
                )[:120],
                "file_size": inspected["size"],
                "source_hash": inspected["hash"],
            }
        )
    return variants


def validate_test_configuration(test):
    if is_demo_token(test.token):
        raise ABTestError("A/B-тест требует реальный WB API токен с правами «Контент» и «Продвижение»")

    card = fetch_card(test)
    media_urls = card_media_urls(card)
    if not media_urls:
        raise ABTestError("В карточке товара нет изображений")
    if len(media_urls) > 30:
        raise ABTestError("В карточке больше 30 изображений")

    for variant in test.variants.all():
        inspected = inspect_variant_image(variant)
        variant.source_hash = inspected["hash"]
        variant.save(update_fields=["source_hash", "updated_at"])
        log_event(
            test,
            "variant_validated",
            f"Проверен вариант «{variant.name}»: {inspected['width']}×{inspected['height']}, {inspected['format']}",
            details={key: value for key, value in inspected.items() if key not in {"hash", "content_hash"}},
        )

    campaigns = fetch_campaigns(test)
    campaign_state = validate_campaigns(test, campaigns)
    if not campaign_state["has_active"]:
        raise ABTestError("Ни одна выбранная рекламная кампания не активна")

    initial_snapshot = capture_snapshot(test)
    if initial_snapshot.views <= 0:
        raise ABTestError("Активные кампании пока не получают показы по выбранному товару")

    test.original_media = media_urls
    runtime = dict(test.runtime or {})
    runtime.update(
        {
            "validation_snapshot_id": initial_snapshot.id,
            "campaign_state": campaign_state,
            "publication_poll_seconds": int((test.settings or {}).get("publication_poll_seconds", PUBLICATION_POLL_SECONDS)),
        }
    )
    test.runtime = runtime
    test.save(update_fields=["original_media", "runtime", "updated_at"])
    log_event(test, "validation_completed", "Проверка завершена, исходная галерея сохранена")
    return test


def open_tests_for_owner(owner):
    """One subscription budget across all cabinets, workspaces and team actors."""
    return ABTest.objects.filter(
        Q(token__cabinet__workspace__organization__owner_id=owner.pk)
        | Q(token__cabinet__isnull=True, token__user_id=owner.pk),
        archived_at__isnull=True,
    ).exclude(
        status__in=(ABTest.STATUS_COMPLETED, ABTest.STATUS_CANCELLED, ABTest.STATUS_FAILED)
    )


def ab_test_usage(user):
    from workspaces.services import get_primary_workspace_membership

    membership = get_primary_workspace_membership(user)
    owner = membership.workspace.organization.owner if membership else user
    limit = plan_limit(owner, "ab_tests", default=0, own_subscription=True)
    used = open_tests_for_owner(owner).count()
    return {"scope": "subscription", "used": used, "limit": limit,
            "remaining": None if limit is None else max(0, limit - used)}


def create_test(user, data, *, variant_files=None):
    token = get_token_for_user(user, data.get("token_id"), "WB API Token")

    name = str(data.get("name") or "").strip()
    nm_id = str(data.get("nm_id") or data.get("nmId") or "").strip()
    if not name:
        raise ABTestError("Введите название теста")
    if not nm_id.isdigit():
        raise ABTestError("nmId должен быть числом")

    interval_minutes = int(number(data.get("interval_minutes"), 30))
    transition_minutes = int(number(data.get("transition_minutes"), 5))
    if not 15 <= interval_minutes <= 24 * 60:
        raise ABTestError("Интервал должен быть от 15 минут до 24 часов")
    if not 0 <= transition_minutes <= 120:
        raise ABTestError("Переходный буфер должен быть от 0 до 120 минут")

    campaigns = normalize_ids(data.get("campaign_ids"))
    if not campaigns:
        raise ABTestError("Укажите хотя бы одну рекламную кампанию")
    if len(campaigns) > 50:
        raise ABTestError("Wildberries принимает не более 50 campaignId за запрос")

    variants = normalize_variants(data.get("variants"), variant_files)
    scheduled_at = parse_scheduled_at(data.get("scheduled_at"))
    settings = {
        "primary_metric": "cart_rate",
        "planned_cycles": max(1, min(100, int(number(data.get("planned_cycles"), number(data.get("minimum_cycles"), 3))))),
        "statistics_version": 2,
        "minimum_views": max(1, int(number(data.get("minimum_views"), 1000))),
        "minimum_clicks": max(1, int(number(data.get("minimum_clicks"), 50))),
        "minimum_cycles": max(1, min(100, int(number(data.get("minimum_cycles"), 3)))),
        "publication_timeout_minutes": min(60, max(1, int(number(data.get("publication_timeout_minutes"), 10)))),
        "publication_poll_seconds": min(60, max(10, int(number(data.get("publication_poll_seconds"), 15)))),
        "hash_tolerance": min(24, max(0, int(number(data.get("hash_tolerance"), 10)))),
        "business_timezone": str(data.get("business_timezone") or DEFAULT_BUSINESS_TIMEZONE),
    }

    settings["planned_cycles"] = max(settings["planned_cycles"], settings["minimum_cycles"])

    try:
        with transaction.atomic():
            # Serialize quota check + reservation across different WB tokens.
            # Validation and WB HTTP calls happen after this transaction commits.
            owner = token_billing_owner(token)
            owner = get_user_model().objects.select_for_update().get(pk=owner.pk)
            tests_limit = plan_limit(owner, "ab_tests", default=0, own_subscription=True)
            active_count = open_tests_for_owner(owner).count()
            if tests_limit is not None and active_count >= tests_limit:
                raise ABTestError(
                    f"Общий лимит подписки — {tests_limit} незавершённых A/B-тестов на все кабинеты и команду. "
                    "Завершите или отмените один из тестов, чтобы создать новый.",
                    details={"scope": "subscription", "limit": tests_limit, "used": active_count},
                )
            test = ABTest.objects.create(
                user=user,
                token=token,
                name=name[:160],
                nm_id=nm_id,
                status=ABTest.STATUS_VALIDATION,
                interval_minutes=interval_minutes,
                transition_minutes=transition_minutes,
                rotation_mode=data.get("rotation_mode") or "sequential",
                campaign_ids=campaigns,
                scheduled_at=scheduled_at,
                final_action=data.get("final_action") or "manual",
                settings=settings,
                next_action_at=timezone.now(),
            )
            for position, item in enumerate(variants):
                ABTestVariant.objects.create(test=test, position=position, **item)
            test.current_variant = test.variants.first()
            test.save(update_fields=["current_variant", "updated_at"])
            log_event(test, "created", "Создан новый A/B-тест")
    except IntegrityError as exc:
        raise ABTestError("Этот товар уже участвует в другом активном A/B-тесте") from exc

    try:
        validate_test_configuration(test)
    except Exception as exc:
        message = str(exc)
        transition_test(test, ABTest.STATUS_FAILED, message="Проверка завершилась ошибкой", error=message)
        if isinstance(exc, ABTestError):
            exc.details = {"test_id": test.id, "status": test.status}
            raise
        raise ABTestError(message, details={"test_id": test.id, "status": test.status}) from exc

    now = timezone.now()
    if test.scheduled_at and test.scheduled_at > now:
        transition_test(
            test,
            ABTest.STATUS_SCHEDULED,
            next_action_at=test.scheduled_at,
            message="Тест проверен и ожидает запланированного запуска",
        )
    else:
        test.started_at = now
        test.save(update_fields=["started_at", "updated_at"])
        transition_test(
            test,
            ABTest.STATUS_UPLOADING,
            next_action_at=now,
            message="Тест проверен и готов к установке первого варианта",
        )
    return test


def variant_source_url(variant):
    if variant.source_file:
        try:
            url = variant.source_file.url
            if url.startswith("/"):
                base_url = str(getattr(settings, "DOMAIN_NAME", "") or "").rstrip("/")
                return f"{base_url}{url}" if base_url else url
            return url
        except (NotImplementedError, ValueError):
            pass
    return variant.source_url or ""


def build_variant_gallery(test, variant):
    source_url = variant.source_url
    if not source_url:
        raise ABTestError(f"У варианта «{variant.name}» отсутствует ссылка на изображение")
    normalized_source = source_url.split("?")[0]
    tail = []
    seen = {normalized_source}
    for url in (test.original_media or [])[1:]:
        normalized = str(url).split("?")[0]
        if normalized and normalized not in seen:
            seen.add(normalized)
            tail.append(url)
    gallery = [source_url, *tail]
    if len(gallery) > 30:
        raise ABTestError("После добавления тестового изображения галерея превышает лимит 30 файлов")
    return gallery


@wb_operation("ab_restore")
def restore_gallery_order(test):
    require_effect("ab_restore")
    return save_gallery(test, test.original_media)


def save_gallery(test, urls, *, attempt=1):
    if not urls:
        raise ABTestError("Нельзя сохранить пустую галерею")
    return wb_request_logged(
        test,
        "POST",
        CONTENT_MEDIA_SAVE_URL,
        test.token.wb_api_token,
        json_body={"nmId": int(test.nm_id), "data": urls},
        timeout=50,
        attempt=attempt,
    )


@wb_operation("ab_change")
def upload_variant_image(test, variant, *, attempt=1):
    require_effect("ab_change")
    if not variant.source_file:
        return save_gallery(test, build_variant_gallery(test, variant), attempt=attempt)

    filename = variant.original_filename or variant.source_file.name.rsplit("/", 1)[-1]
    content_type = variant.content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
    try:
        with variant.source_file.open("rb") as stored_file:
            return wb_request_logged(
                test,
                "POST",
                CONTENT_MEDIA_UPLOAD_URL,
                test.token.wb_api_token,
                headers={
                    "X-Nm-Id": str(test.nm_id),
                    "X-Photo-Number": "1",
                },
                files={"uploadfile": (filename, stored_file, content_type)},
                timeout=60,
                attempt=attempt,
            )
    except (OSError, ValueError) as exc:
        raise ABTestError(f"Не удалось прочитать сохранённый файл варианта «{variant.name}»") from exc


def current_main_image(test, *, inspect=False):
    card = fetch_card(test)
    urls = card_media_urls(card)
    url = urls[0] if urls else ""
    if not url:
        raise ABTestError("Wildberries вернул карточку без главного изображения")
    details = inspect_image(url, enforce_requirements=False) if inspect else None
    return url, details, card


def verify_current_variant(test):
    variant = test.current_variant
    if not variant:
        return False, "", None
    current_url, inspected, _ = current_main_image(test, inspect=True)
    tolerance = int((test.settings or {}).get("hash_tolerance", 10))
    matches = hash_distance(variant.source_hash, inspected["hash"]) <= tolerance
    return matches, current_url, inspected


def active_variants(test):
    return list(test.variants.filter(status__in=["active", "winner"]).order_by("position", "id"))


def next_variant(test, *, repeat=False):
    variants = active_variants(test)
    if not variants:
        raise ABTestError("В тесте не осталось активных вариантов")
    if repeat or not test.current_variant_id:
        return test.current_variant if test.current_variant in variants else variants[0], False
    current_index = next(
        (index for index, variant in enumerate(variants) if variant.id == test.current_variant_id),
        -1,
    )
    if current_index < 0 and test.current_variant:
        next_after_current = next(
            (
                variant
                for variant in variants
                if (variant.position, variant.id) > (test.current_variant.position, test.current_variant.id)
            ),
            None,
        )
        return (next_after_current, False) if next_after_current else (variants[0], True)
    next_index = (current_index + 1) % len(variants)
    return variants[next_index], next_index == 0


def mark_open_interval_invalid(test, reason, *, message=None):
    interval = test.intervals.filter(status="pending").order_by("-id").first()
    if not interval:
        return None
    interval.ended_at = timezone.now()
    interval.actual_duration_seconds = max(0, int((interval.ended_at - interval.started_at).total_seconds()))
    interval.status = "invalid"
    interval.is_valid = False
    interval.included_in_totals = False
    interval.invalid_reason = reason[:255]
    interval.save(
        update_fields=[
            "ended_at",
            "actual_duration_seconds",
            "status",
            "is_valid",
            "included_in_totals",
            "invalid_reason",
        ]
    )
    log_event(test, "interval_invalidated", message or f"Интервал исключён: {reason}", level="warning")
    return interval


def recalculate_variant_totals(test):
    for variant in test.variants.all():
        totals = variant.intervals.filter(
            is_valid=True,
            included_in_totals=True,
            status__in=["valid", "no_activity"],
        ).aggregate(
            views=Sum("views_delta"),
            clicks=Sum("clicks_delta"),
            atbs=Sum("atbs_delta"),
            orders=Sum("orders_delta"),
            cost=Sum("cost_delta"),
            exposure=Sum("actual_duration_seconds"),
        )
        variant.total_views = totals["views"] or 0
        variant.total_clicks = totals["clicks"] or 0
        variant.total_atbs = totals["atbs"] or 0
        variant.total_orders = totals["orders"] or 0
        variant.total_cost = totals["cost"] or Decimal("0.00")
        variant.total_exposure_seconds = totals["exposure"] or 0
        variant.save(
            update_fields=[
                "total_views",
                "total_clicks",
                "total_atbs",
                "total_orders",
                "total_cost",
                "total_exposure_seconds",
                "updated_at",
            ]
        )


def finalize_interval(interval, end_snapshot, *, ended_at=None, force_no_activity=False):
    ended_at = ended_at or timezone.now()
    start = interval.start_snapshot
    deltas = {
        "views_delta": end_snapshot.views - start.views,
        "clicks_delta": end_snapshot.clicks - start.clicks,
        "atbs_delta": end_snapshot.atbs - start.atbs,
        "orders_delta": end_snapshot.orders - start.orders,
        "cost_delta": end_snapshot.cost - start.cost,
    }
    negative = any(value < 0 for value in deltas.values())
    interval.end_snapshot = end_snapshot
    interval.ended_at = ended_at
    interval.actual_duration_seconds = max(0, int((ended_at - interval.started_at).total_seconds()))
    for key, value in deltas.items():
        setattr(interval, key, value)
    if negative:
        interval.status = "invalid"
        interval.is_valid = False
        interval.included_in_totals = False
        interval.invalid_reason = "negative_delta"
    elif force_no_activity or all(value == 0 for value in deltas.values()):
        interval.status = "no_activity"
        interval.is_valid = True
        interval.invalid_reason = ""
    else:
        interval.status = "valid"
        interval.is_valid = True
        interval.invalid_reason = ""
    interval.save()
    return interval


def state_uploading(test):
    variant = test.current_variant
    if not variant or variant.status == "excluded":
        variant, _ = next_variant(test)
        test.current_variant = variant
        test.save(update_fields=["current_variant", "updated_at"])

    runtime = dict(test.runtime or {})
    attempt = int(runtime.get("upload_attempt", 0)) + 1
    previous_url = ""
    try:
        previous_url, _, _ = current_main_image(test, inspect=False)
    except ABTestError:
        pass
    upload_variant_image(test, variant, attempt=attempt)
    now = timezone.now()
    timeout_minutes = int((test.settings or {}).get("publication_timeout_minutes", 10))
    runtime.update(
        {
            "upload_attempt": attempt,
            "upload_sent_at": now.isoformat(),
            "publication_deadline": (now + timedelta(minutes=timeout_minutes)).isoformat(),
            "previous_main_url": previous_url,
            "requested_variant_id": variant.id,
        }
    )
    test.runtime = runtime
    test.save(update_fields=["runtime", "updated_at"])
    poll_seconds = int((test.settings or {}).get("publication_poll_seconds", PUBLICATION_POLL_SECONDS))
    transition_test(
        test,
        ABTest.STATUS_WAITING,
        next_action_at=now + timedelta(seconds=poll_seconds),
        message=f"Вариант «{variant.name}» отправлен в Wildberries, попытка {attempt}",
    )
    enqueue_test(test, countdown=poll_seconds)


def state_waiting(test):
    runtime = dict(test.runtime or {})
    try:
        matches, current_url, inspected = verify_current_variant(test)
    except ABTestError as exc:
        matches, current_url, inspected = False, "", None
        runtime["last_publication_error"] = str(exc)

    if matches:
        now = timezone.now()
        test.current_variant.published_url = current_url
        test.current_variant.save(update_fields=["published_url", "updated_at"])
        runtime.update(
            {
                "published_at": now.isoformat(),
                "published_url": current_url,
                "published_hash": inspected["hash"] if inspected else "",
                "upload_attempt": 0,
            }
        )
        test.runtime = runtime
        test.save(update_fields=["runtime", "updated_at"])
        transition_test(
            test,
            ABTest.STATUS_BUFFER,
            next_action_at=now + timedelta(minutes=test.transition_minutes),
            message=f"Публикация варианта «{test.current_variant.name}» подтверждена",
        )
        enqueue_test(test, countdown=max(1, test.transition_minutes * 60))
        return

    deadline = parse_datetime(runtime.get("publication_deadline") or "")
    now = timezone.now()
    attempt = int(runtime.get("upload_attempt", 1))
    if deadline and now >= deadline:
        if attempt < UPLOAD_MAX_ATTEMPTS:
            test.runtime = runtime
            test.save(update_fields=["runtime", "updated_at"])
            transition_test(
                test,
                ABTest.STATUS_UPLOADING,
                next_action_at=now,
                message=f"Публикация не подтверждена, повторная загрузка {attempt + 1}/{UPLOAD_MAX_ATTEMPTS}",
            )
            enqueue_test(test, countdown=1)
        else:
            mark_open_interval_invalid(test, "publication_failed")
            transition_test(
                test,
                ABTest.STATUS_PAUSED,
                message="Тест приостановлен после трёх неудачных загрузок",
                error=runtime.get("last_publication_error") or "Изображение не появилось в карточке",
            )
        return

    poll_seconds = int((test.settings or {}).get("publication_poll_seconds", PUBLICATION_POLL_SECONDS))
    test.runtime = runtime
    test.next_action_at = now + timedelta(seconds=poll_seconds)
    test.save(update_fields=["runtime", "next_action_at", "updated_at"])
    enqueue_test(test, countdown=poll_seconds)


def campaigns_are_active(test):
    state = validate_campaigns(test, fetch_campaigns(test))
    runtime = dict(test.runtime or {})
    runtime["campaign_state"] = state
    test.runtime = runtime
    test.save(update_fields=["runtime", "updated_at"])
    return state["has_active"]


def state_transition_buffer(test):
    matches, _, _ = verify_current_variant(test)
    if not matches:
        mark_open_interval_invalid(test, "manual_image_change")
        transition_test(
            test,
            ABTest.STATUS_PAUSED,
            message="Главное изображение изменено вручную или сторонним сервисом",
            error="Текущее photos[0] не соответствует активному варианту",
        )
        return
    if not campaigns_are_active(test):
        transition_test(
            test,
            ABTest.STATUS_PAUSED,
            message="Все выбранные рекламные кампании остановлены",
            error="Нет активных рекламных кампаний",
        )
        return
    transition_test(
        test,
        ABTest.STATUS_START_SNAPSHOT,
        next_action_at=timezone.now(),
        message="Переходный буфер завершён",
    )
    enqueue_test(test, countdown=1)


def state_start_snapshot(test):
    matches, _, _ = verify_current_variant(test)
    if not matches:
        transition_test(
            test,
            ABTest.STATUS_PAUSED,
            message="Перед начальным снимком обнаружена ручная смена изображения",
            error="Главное изображение не соответствует активному варианту",
        )
        return
    snapshot = capture_snapshot(test)
    sequence = (test.intervals.aggregate(value=Max("sequence_number"))["value"] or 0) + 1
    interval = ABTestInterval.objects.create(
        test=test,
        variant=test.current_variant,
        cycle_number=test.current_cycle,
        sequence_number=sequence,
        started_at=snapshot.captured_at,
        start_snapshot=snapshot,
    )
    test.current_interval_number = sequence
    test.save(update_fields=["current_interval_number", "updated_at"])
    transition_test(
        test,
        ABTest.STATUS_RUNNING,
        next_action_at=snapshot.captured_at + timedelta(minutes=test.interval_minutes),
        message=f"Начат интервал #{sequence} для «{test.current_variant.name}»",
    )
    enqueue_test(test, countdown=test.interval_minutes * 60)
    return interval


def split_midnight_interval(test, interval, current_snapshot):
    start_date = interval.start_snapshot.business_date
    current_date = current_snapshot.business_date
    previous_end = capture_snapshot(test, start_date)
    local_midnight = datetime.combine(current_date, time.min, tzinfo=business_timezone(test))
    midnight_utc = local_midnight.astimezone(ZoneInfo("UTC"))
    interval.is_extended = True
    interval.save(update_fields=["is_extended"])
    finalize_interval(interval, previous_end, ended_at=midnight_utc)

    sequence = (test.intervals.aggregate(value=Max("sequence_number"))["value"] or 0) + 1
    zero_snapshot = capture_snapshot(
        test,
        current_date,
        captured_at=midnight_utc,
        raw_override={"synthetic": "business_day_start"},
    )
    second = ABTestInterval.objects.create(
        test=test,
        variant=interval.variant,
        cycle_number=interval.cycle_number,
        sequence_number=sequence,
        started_at=midnight_utc,
        start_snapshot=zero_snapshot,
        is_extended=True,
    )
    finalize_interval(second, current_snapshot)
    test.current_interval_number = sequence
    test.save(update_fields=["current_interval_number", "updated_at"])
    log_event(test, "midnight_split", "Интервал разделён на две части при переходе через полночь")
    return [interval, second]


def state_end_snapshot(test):
    interval = test.intervals.filter(status="pending").select_related("start_snapshot", "variant").order_by("-id").first()
    if not interval:
        transition_test(
            test,
            ABTest.STATUS_SWITCHING,
            next_action_at=timezone.now(),
            message="Открытый интервал не найден, переход к следующему варианту",
        )
        enqueue_test(test, countdown=1)
        return

    if interval_has_commercial_changes(test, interval):
        mark_open_interval_invalid(test, "commercial_conditions_changed")
        recalculate_variant_totals(test)
        transition_test(test, ABTest.STATUS_PAUSED,
            message="Изменились цена или рекламная ставка; интервал исключён, тест приостановлен",
            error="Условия вариантов несопоставимы")
        return
    matches, _, _ = verify_current_variant(test)
    if not matches:
        mark_open_interval_invalid(test, "manual_image_change")
        recalculate_variant_totals(test)
        transition_test(
            test,
            ABTest.STATUS_PAUSED,
            message="Перед конечным снимком обнаружена ручная смена изображения",
            error="Интервал исключён из итогов",
        )
        return
    if not campaigns_are_active(test):
        mark_open_interval_invalid(test, "campaigns_inactive")
        recalculate_variant_totals(test)
        transition_test(
            test,
            ABTest.STATUS_PAUSED,
            message="Рекламные кампании остановлены, неполный интервал исключён",
            error="Нет активных рекламных кампаний",
        )
        return

    snapshot = capture_snapshot(test)
    start = interval.start_snapshot
    unchanged = (
        snapshot.business_date == start.business_date
        and snapshot.views == start.views
        and snapshot.clicks == start.clicks
        and snapshot.atbs == start.atbs
        and snapshot.orders == start.orders
        and snapshot.cost == start.cost
    )
    if unchanged and interval.retries < NO_ACTIVITY_MAX_RETRIES:
        interval.retries += 1
        interval.save(update_fields=["retries"])
        next_attempt = timezone.now() + timedelta(minutes=NO_ACTIVITY_RETRY_MINUTES)
        test.next_action_at = next_attempt
        test.save(update_fields=["next_action_at", "updated_at"])
        log_event(
            test,
            "stats_retry",
            f"Статистика не изменилась, повтор {interval.retries}/{NO_ACTIVITY_MAX_RETRIES} через 3 минуты",
            level="warning",
        )
        enqueue_test(test, countdown=NO_ACTIVITY_RETRY_MINUTES * 60)
        return

    if snapshot.business_date != start.business_date:
        finalized = split_midnight_interval(test, interval, snapshot)
    else:
        finalized = [finalize_interval(interval, snapshot, force_no_activity=unchanged)]
    recalculate_variant_totals(test)
    invalid = [item for item in finalized if not item.is_valid]
    log_event(
        test,
        "interval_finished",
        (
            f"Интервал #{interval.sequence_number} завершён"
            if not invalid
            else f"Интервал #{interval.sequence_number} невалиден из-за отрицательной разницы"
        ),
        level="warning" if invalid else "info",
    )
    transition_test(
        test,
        ABTest.STATUS_SWITCHING,
        next_action_at=timezone.now(),
        message="Результат интервала сохранён",
    )
    enqueue_test(test, countdown=1)


def state_switching(test):
    variant, wrapped = next_variant(test)
    settings = test.settings or {}
    if wrapped and settings.get("statistics_version") == 2 and test.current_cycle >= settings.get("planned_cycles", 3):
        comparison = build_test_comparison(test, final=True)
        action = test.final_action
        if action == "winner" and not comparison["winner"]:
            action = "manual"
        complete_test(test, final_action=action)
        return
    if wrapped:
        test.current_cycle += 1
    test.current_variant = variant
    runtime = dict(test.runtime or {})
    runtime["upload_attempt"] = 0
    runtime["end_snapshot_retries"] = 0
    test.runtime = runtime
    test.save(update_fields=["current_variant", "current_cycle", "runtime", "updated_at"])
    transition_test(
        test,
        ABTest.STATUS_UPLOADING,
        next_action_at=timezone.now(),
        message=f"Выбран следующий вариант «{variant.name}», цикл {test.current_cycle}",
    )
    enqueue_test(test, countdown=1)


def state_running(test):
    transition_test(
        test,
        ABTest.STATUS_END_SNAPSHOT,
        next_action_at=timezone.now(),
        message="Экспозиция завершена, получаем конечный снимок",
    )
    enqueue_test(test, countdown=1)


STATE_HANDLERS = {
    ABTest.STATUS_UPLOADING: state_uploading,
    ABTest.STATUS_WAITING: state_waiting,
    ABTest.STATUS_BUFFER: state_transition_buffer,
    ABTest.STATUS_START_SNAPSHOT: state_start_snapshot,
    ABTest.STATUS_RUNNING: state_running,
    ABTest.STATUS_END_SNAPSHOT: state_end_snapshot,
    ABTest.STATUS_SWITCHING: state_switching,
}


def enqueue_test(test, *, countdown=1):
    if test.status not in ABTest.ACTIVE_STATUSES or test.status == ABTest.STATUS_PAUSED:
        return
    if int(countdown) > 60:
        return
    from .tasks import process_ab_test_state

    process_ab_test_state.apply_async(args=[test.id], countdown=max(1, int(countdown)))


@contextmanager
def processing_lock(test_id):
    lock_key = f"ab_tests:process:{test_id}"
    lock_id = hashlib.sha256(f"{test_id}:{timezone.now().timestamp()}".encode()).hexdigest()
    acquired = cache.add(lock_key, lock_id, timeout=PROCESS_LOCK_SECONDS)
    try:
        yield acquired
    finally:
        if acquired and cache.get(lock_key) == lock_id:
            cache.delete(lock_key)


def process_test(test_id):
    with processing_lock(test_id) as acquired:
        if not acquired:
            return {"test_id": test_id, "skipped": "locked"}
        test = (
            ABTest.objects.select_related("token", "current_variant")
            .filter(id=test_id)
            .first()
        )
        if not test or test.status not in ABTest.ACTIVE_STATUSES or test.status == ABTest.STATUS_PAUSED:
            return {"test_id": test_id, "skipped": "inactive"}
        now = timezone.now()
        if test.next_action_at and test.next_action_at > now:
            return {"test_id": test_id, "skipped": "not_due"}
        if test.status == ABTest.STATUS_SCHEDULED:
            if not test.started_at:
                test.started_at = now
                test.save(update_fields=["started_at", "updated_at"])
            transition_test(
                test,
                ABTest.STATUS_UPLOADING,
                next_action_at=now,
                message="Наступило время запланированного запуска",
            )
            enqueue_test(test, countdown=1)
            return {"test_id": test_id, "status": test.status}

        handler = STATE_HANDLERS.get(test.status)
        if not handler:
            return {"test_id": test_id, "skipped": f"no_handler:{test.status}"}
        try:
            handler(test)
            runtime = dict(test.runtime or {})
            runtime["state_error_attempts"] = 0
            test.runtime = runtime
            test.save(update_fields=["runtime", "updated_at"])
        except ABTestRetryLater as exc:
            next_attempt = timezone.now() + timedelta(seconds=exc.retry_after)
            test.next_action_at = next_attempt
            test.save(update_fields=["next_action_at", "updated_at"])
            log_event(test, "rate_limit", str(exc), level="warning", details={"retry_after": exc.retry_after})
            enqueue_test(test, countdown=exc.retry_after)
        except ABTestAPIError as exc:
            if exc.wb_status == 401:
                mark_open_interval_invalid(test, "api_401")
                transition_test(
                    test,
                    ABTest.STATUS_PAUSED,
                    message="Тест остановлен: WB API отклонил токен",
                    error="Проверьте Content/Promotion API токены и повторно запустите тест",
                )
            else:
                retry_state_error(test, exc)
        except Exception as exc:
            retry_state_error(test, exc)
        return {"test_id": test_id, "status": test.status}


def retry_state_error(test, exc):
    runtime = dict(test.runtime or {})
    attempts = int(runtime.get("state_error_attempts", 0)) + 1
    runtime["state_error_attempts"] = attempts
    runtime["last_state_error"] = str(exc)
    test.runtime = runtime
    if attempts >= 3:
        mark_open_interval_invalid(test, "state_error")
        test.save(update_fields=["runtime", "updated_at"])
        transition_test(
            test,
            ABTest.STATUS_PAUSED,
            message="Тест приостановлен после повторных ошибок",
            error=str(exc),
        )
        return
    delay = min(300, 30 * (2 ** (attempts - 1)))
    test.next_action_at = timezone.now() + timedelta(seconds=delay)
    test.error = str(exc)
    test.save(update_fields=["runtime", "next_action_at", "error", "updated_at"])
    log_event(
        test,
        "state_retry",
        f"Ошибка шага, повтор {attempts}/3 через {delay} секунд",
        level="warning",
        error=str(exc),
    )
    enqueue_test(test, countdown=delay)


def resume_test(test):
    if test.status != ABTest.STATUS_PAUSED:
        raise ABTestError("Продолжить можно только приостановленный тест")
    if not test.current_variant:
        test.current_variant = active_variants(test)[0]
        test.save(update_fields=["current_variant", "updated_at"])
    mark_open_interval_invalid(test, "resume_after_pause")
    if not campaigns_are_active(test):
        raise ABTestError("Нельзя продолжить тест: нет активных рекламных кампаний")
    matches, _, _ = verify_current_variant(test)
    target_status = ABTest.STATUS_BUFFER if matches else ABTest.STATUS_UPLOADING
    next_action = timezone.now() + (timedelta(minutes=test.transition_minutes) if matches else timedelta())
    transition_test(
        test,
        target_status,
        next_action_at=next_action,
        message="Тест продолжен; будет создан новый начальный снимок",
    )
    enqueue_test(test, countdown=max(1, int((next_action - timezone.now()).total_seconds())))
    return test


def pause_test(test, reason="Приостановлено пользователем"):
    if test.status not in ABTest.ACTIVE_STATUSES or test.status == ABTest.STATUS_PAUSED:
        raise ABTestError("Тест уже остановлен")
    mark_open_interval_invalid(test, "manual_pause")
    recalculate_variant_totals(test)
    transition_test(test, ABTest.STATUS_PAUSED, message=reason)
    return test


def skip_variant(test, *, repeat=False):
    if test.status not in ABTest.ACTIVE_STATUSES:
        raise ABTestError("Тест не активен")
    mark_open_interval_invalid(test, "manual_repeat" if repeat else "manual_skip")
    if not repeat:
        variant, wrapped = next_variant(test)
        if wrapped:
            test.current_cycle += 1
        test.current_variant = variant
        test.save(update_fields=["current_variant", "current_cycle", "updated_at"])
    transition_test(
        test,
        ABTest.STATUS_UPLOADING,
        next_action_at=timezone.now(),
        message="Текущий интервал будет повторён" if repeat else "Переход к следующей фотографии",
    )
    enqueue_test(test, countdown=1)
    return test


def exclude_interval(test, interval_id, included=False):
    try:
        interval = test.intervals.get(id=interval_id)
    except ABTestInterval.DoesNotExist as exc:
        raise ABTestError("Интервал не найден", status_code=404) from exc
    interval.included_in_totals = bool(included)
    if not included and interval.status not in {"invalid", "pending"}:
        interval.status = "excluded"
    elif included and interval.is_valid:
        interval.status = "no_activity" if not any(
            [interval.views_delta, interval.clicks_delta, interval.atbs_delta, interval.orders_delta, interval.cost_delta]
        ) else "valid"
    interval.save(update_fields=["included_in_totals", "status"])
    recalculate_variant_totals(test)
    log_event(
        test,
        "interval_inclusion",
        f"Интервал #{interval.sequence_number} {'включён в итоги' if included else 'исключён из итогов'}",
    )
    return interval


@transaction.atomic
def exclude_variant(test, variant_id):
    if test.archived_at or test.status not in ABTest.ACTIVE_STATUSES:
        raise ABTestError("Ротация уже завершена", status_code=409)
    try:
        variant = test.variants.get(id=variant_id)
    except ABTestVariant.DoesNotExist as exc:
        raise ABTestError("Вариант не найден", status_code=404) from exc
    if variant.status == "excluded":
        raise ABTestError("Вариант уже исключён")
    if test.variants.exclude(status="excluded").count() <= 2:
        raise ABTestError("В A/B-тесте должны остаться минимум два варианта")
    variant.status = "excluded"
    variant.save(update_fields=["status", "updated_at"])
    log_event(test, "variant_excluded", f"Вариант «{variant.name}» исключён из ротации", level="warning")
    if test.current_variant_id == variant.id:
        if test.status in (ABTest.STATUS_PAUSED, ABTest.STATUS_SCHEDULED):
            test.current_variant, _ = next_variant(test)
            test.save(update_fields=["current_variant", "updated_at"])
        else:
            skip_variant(test)
    return variant


def interval_has_commercial_changes(test, interval):
    from django.db.models import F
    from price_tools.models import RepricerLog
    from promotion_tools.models import AutoBidderLog

    price_changes = RepricerLog.objects.filter(token=test.token, article_id=test.nm_id,
        created_at__gte=interval.started_at, status__in=("processing", "applied", "sent"))
    bid_changes = AutoBidderLog.objects.filter(token=test.token, article_id=test.nm_id,
        created_at__gte=interval.started_at, status__in=("processing", "applied", "sent"))
    return price_changes.exclude(new_price=F("old_price")).exists() or bid_changes.exclude(new_bid=F("old_bid")).exists()


def two_proportion_p_value(first_successes, first_total, second_successes, second_total):
    from .statistical_comparison import compare_proportions
    return compare_proportions(first_successes, first_total, second_successes, second_total)["p_value"]


def variant_metrics(variant, *, interval_stats=None, thresholds=None):
    thresholds = thresholds or {}
    interval_stats = interval_stats or {}
    views = variant.total_views
    clicks = variant.total_clicks
    atbs = variant.total_atbs
    orders = variant.total_orders
    cost = variant.total_cost
    intervals_count = interval_stats.get("intervals_count", 0)
    cycles_count = interval_stats.get("cycles_count", 0)
    enough = (
        views >= int(thresholds.get("minimum_views", 1000))
        and clicks >= int(thresholds.get("minimum_clicks", 50))
        and cycles_count >= int(thresholds.get("minimum_cycles", 3))
    )
    return {
        "id": variant.id,
        "name": variant.name,
        "source_url": variant_source_url(variant),
        "original_filename": variant.original_filename,
        "file_size": variant.file_size,
        "published_url": variant.published_url,
        "position": variant.position,
        "status": variant.status,
        "intervals_count": intervals_count,
        "cycles_count": cycles_count,
        "exposure_seconds": variant.total_exposure_seconds,
        "views": views,
        "clicks": clicks,
        "atbs": atbs,
        "orders": orders,
        "cost": float(cost),
        "ctr": percentage(clicks, views),
        "cr1": percentage(atbs, clicks),
        "cart_rate": percentage(atbs, views),
        "cpc": round(float(cost) / clicks, 2) if clicks else None,
        "cost_per_atb": round(float(cost) / atbs, 2) if atbs else None,
        "data_status": "enough" if enough else "preliminary",
        "is_sufficient": enough,
    }


def build_test_comparison(test, *, final=False):
    thresholds = test.settings or {}
    interval_rows = (
        test.intervals.filter(is_valid=True, included_in_totals=True, status__in=["valid", "no_activity"])
        .values("variant_id")
        .annotate(
            intervals_count=models_count("id"),
            cycles_count=models_count("cycle_number", distinct=True),
        )
    )
    interval_map = {row["variant_id"]: row for row in interval_rows}
    variants = [
        variant_metrics(variant, interval_stats=interval_map.get(variant.id), thresholds=thresholds)
        for variant in test.variants.all()
    ]
    rankings = {}
    for metric in ("ctr", "cr1", "cart_rate"):
        ordered = sorted(
            [item for item in variants if item[metric] is not None and item["status"] != "excluded"],
            key=lambda item: item[metric],
            reverse=True,
        )
        rankings[metric] = [item["id"] for item in ordered]
        for rank, item in enumerate(ordered, start=1):
            item[f"{metric}_rank"] = rank

    eligible = [item for item in variants if item["status"] != "excluded" and item["is_sufficient"]]
    winner = None
    winner_status = "insufficient_data"
    p_value = None
    comparisons = []
    active = [item for item in variants if item["status"] != "excluded"]
    planned_cycles = int(thresholds.get("planned_cycles", thresholds.get("minimum_cycles", 3)))
    ready = len(eligible) == len(active) and len(eligible) >= 2 and all(item["cycles_count"] >= planned_cycles for item in eligible)
    if ready:
        from itertools import combinations
        from .statistical_comparison import compare_proportions
        for first, second in combinations(eligible, 2):
            result = compare_proportions(first["atbs"], first["views"], second["atbs"], second["views"])
            comparisons.append({"first": first["id"], "second": second["id"], **result, "adjusted_p_value": None})
        if all(item["p_value"] is not None for item in comparisons):
            ordered_pairs = sorted(comparisons, key=lambda item: item["p_value"])
            previous = 0.0
            for index, item in enumerate(ordered_pairs):
                previous = max(previous, min(1.0, item["p_value"] * (len(ordered_pairs) - index)))
                item["adjusted_p_value"] = previous
            ordered = sorted(eligible, key=lambda item: item["cart_rate"] if item["cart_rate"] is not None else -1, reverse=True)
            first = ordered[0]
            leader_pairs = [item for item in comparisons if first["id"] in (item["first"], item["second"])]
            p_value = max(item["adjusted_p_value"] for item in leader_pairs)
            exposure = [item["exposure_seconds"] for item in eligible]
            balanced = bool(max(exposure)) and min(exposure) / max(exposure) >= 0.8
            if len(active) != len(variants):
                winner_status = "conditions_changed"
            elif not (final or test.status == ABTest.STATUS_COMPLETED):
                winner_status = "preliminary"
            elif not balanced:
                winner_status = "conditions_unbalanced"
            elif p_value < 0.05 and all(first["cart_rate"] > other["cart_rate"] for other in ordered[1:]):
                winner = first
                winner_status = "winner"
            else:
                winner_status = "no_significant_winner"
        else:
            winner_status = "insufficient_events" if any(item.get("reason") == "sparse_table_limit" for item in comparisons) else "invalid_metrics"
    return {
        "variants": variants, "rankings": rankings, "winner": winner, "winner_status": winner_status,
        "p_value": round(p_value, 6) if p_value is not None else None,
        "comparisons": comparisons, "primary_metric": "cart_rate", "correction": "holm_all_pairs",
        "planned_cycles": planned_cycles, "causal_effect_proven": False,
        "interpretation": "sequential_observation", "statistics_version": 3,
        "independent_observations_verified": False,
    }



def models_count(field, distinct=False):
    from django.db.models import Count

    return Count(field, distinct=distinct)


def interval_payload(interval):
    return {
        "id": interval.id,
        "variant_id": interval.variant_id,
        "variant_name": interval.variant.name,
        "cycle_number": interval.cycle_number,
        "sequence_number": interval.sequence_number,
        "started_at": interval.started_at,
        "ended_at": interval.ended_at,
        "actual_duration_seconds": interval.actual_duration_seconds,
        "views": interval.views_delta,
        "clicks": interval.clicks_delta,
        "atbs": interval.atbs_delta,
        "orders": interval.orders_delta,
        "cost": float(interval.cost_delta),
        "ctr": percentage(interval.clicks_delta, interval.views_delta),
        "cr1": percentage(interval.atbs_delta, interval.clicks_delta),
        "cart_rate": percentage(interval.atbs_delta, interval.views_delta),
        "status": interval.status,
        "is_valid": interval.is_valid,
        "included_in_totals": interval.included_in_totals,
        "is_extended": interval.is_extended,
        "invalid_reason": interval.invalid_reason,
        "retries": interval.retries,
        "errors": interval.errors or [],
    }


def chart_payload(intervals):
    return [
        {
            "interval_id": item["id"],
            "variant_id": item["variant_id"],
            "variant_name": item["variant_name"],
            "cycle": item["cycle_number"],
            "time": item["started_at"],
            "views": item["views"],
            "clicks": item["clicks"],
            "atbs": item["atbs"],
            "ctr": item["ctr"],
            "cr1": item["cr1"],
            "cart_rate": item["cart_rate"],
            "included": item["included_in_totals"],
        }
        for item in intervals
        if item["is_valid"]
    ]


def serialize_test(test, *, detail=False):
    comparison = (
        (test.final_summary or {}).get("comparison")
        if test.archived_at and (test.final_summary or {}).get("comparison")
        else build_test_comparison(test)
    )
    current_interval = (
        test.intervals.select_related("variant").filter(status="pending").order_by("-id").first()
        if not test.archived_at
        else None
    )
    payload = {
        "id": test.id,
        "name": test.name,
        "nm_id": test.nm_id,
        "status": test.status,
        "status_label": "Остановлен досрочно" if (test.final_summary or {}).get("stopped_early") else test.get_status_display(),
        "stopped_early": bool((test.final_summary or {}).get("stopped_early")),
        "interval_minutes": test.interval_minutes,
        "transition_minutes": test.transition_minutes,
        "rotation_mode": test.rotation_mode,
        "campaign_ids": test.campaign_ids,
        "token_id": test.token_id,
        "token_name": test.token.token_name,
        "current_variant_id": test.current_variant_id,
        "current_cycle": test.current_cycle,
        "current_interval_number": test.current_interval_number,
        "scheduled_at": test.scheduled_at,
        "started_at": test.started_at,
        "completed_at": test.completed_at,
        "archived_at": test.archived_at,
        "next_action_at": test.next_action_at,
        "last_success_at": test.last_success_at,
        "final_action": test.final_action,
        "settings": test.settings,
        "error": test.error,
        "created_at": test.created_at,
        "comparison": comparison,
        "current_interval": interval_payload(current_interval) if current_interval else None,
        "current_published_at": (test.runtime or {}).get("published_at"),
        "final_summary": test.final_summary or {},
        "campaign_state": (test.runtime or {}).get("campaign_state") or {},
    }
    if detail and (not test.archived_at or payload["stopped_early"]):
        intervals = [
            interval_payload(item)
            for item in test.intervals.select_related("variant").order_by("-sequence_number", "-id")[:200]
        ]
        intervals.reverse()
        payload["original_media"] = test.original_media
        payload["intervals"] = intervals
        payload["charts"] = chart_payload(intervals)
        payload["logs"] = [
            {
                "id": item.id,
                "level": item.level,
                "action": item.action,
                "message": item.message,
                "method": item.method,
                "endpoint": item.endpoint,
                "http_status": item.http_status,
                "attempt": item.attempt,
                "error": item.error,
                "details": item.details,
                "created_at": item.created_at,
            }
            for item in test.logs.all()[:100]
        ]
    return payload


def archive_test(test, *, stopped_early=False):
    comparison = build_test_comparison(test)
    test.final_summary = {
        "comparison": comparison,
        "completed_at": test.completed_at.isoformat() if test.completed_at else None,
        "original_main": (test.original_media or [""])[0],
    }
    if stopped_early:
        test.final_summary["stopped_early"] = True
        test.final_summary["comparison"].update(winner=None, winner_status="stopped_early")
    test.archived_at = timezone.now()
    test.save(update_fields=["final_summary", "archived_at", "updated_at"])
    if not stopped_early:
        test.intervals.all().delete()
        test.snapshots.all().delete()
        test.logs.all().delete()
    return test


def complete_test(test, *, final_action=None, winner_variant_id=None):
    if test.status in {ABTest.STATUS_COMPLETED, ABTest.STATUS_CANCELLED}:
        raise ABTestError("Тест уже завершён")
    mark_open_interval_invalid(test, "test_completed")
    recalculate_variant_totals(test)
    comparison = build_test_comparison(test, final=True)
    action = final_action or test.final_action
    target_variant = None

    if action == "winner":
        if winner_variant_id:
            try:
                target_variant = test.variants.get(id=winner_variant_id, status__in=["active", "winner"])
            except ABTestVariant.DoesNotExist as exc:
                raise ABTestError("Выбранный вариант не найден") from exc
        elif comparison["winner"]:
            target_variant = test.variants.get(id=comparison["winner"]["id"])
        else:
            raise ABTestError("Статистически выраженного победителя пока нет; выберите вариант вручную")
        upload_variant_image(test, target_variant)
        test.variants.exclude(id=target_variant.id).filter(status="winner").update(status="active")
        target_variant.status = "winner"
        target_variant.save(update_fields=["status", "updated_at"])
    elif action == "original":
        restore_gallery_order(test)
    elif action == "last":
        if test.current_variant:
            upload_variant_image(test, test.current_variant)
    elif action != "manual":
        raise ABTestError("Неизвестное действие после завершения")

    now = timezone.now()
    test.final_action = action
    test.completed_at = now
    test.next_action_at = None
    test.status = ABTest.STATUS_COMPLETED
    test.state_changed_at = now
    test.error = ""
    test.save(
        update_fields=[
            "final_action",
            "completed_at",
            "next_action_at",
            "status",
            "state_changed_at",
            "error",
            "updated_at",
        ]
    )
    log_event(test, "completed", f"Тест завершён, действие: {test.get_final_action_display()}")
    return archive_test(test)


@transaction.atomic
def stop_test(test):
    """Stop rotation locally. Keep diagnostic history and freeze only completed intervals."""
    if test.status not in ABTest.ACTIVE_STATUSES or test.archived_at:
        raise ABTestError("Тест уже остановлен или завершён", status_code=409)
    mark_open_interval_invalid(test, "Досрочная остановка")
    recalculate_variant_totals(test)
    test.status = ABTest.STATUS_CANCELLED
    test.completed_at = test.state_changed_at = timezone.now()
    test.next_action_at = None
    test.final_action = "manual"
    test.error = ""
    test.save(update_fields=["status", "completed_at", "state_changed_at", "next_action_at",
                             "final_action", "error", "updated_at"])
    log_event(test, "stopped_early", "Тест остановлен досрочно без выбора победителя и изменения галереи")
    return archive_test(test, stopped_early=True)


def cancel_test(test, *, restore_original=True):
    if restore_original and test.original_media:
        restore_gallery_order(test)
    mark_open_interval_invalid(test, "cancelled")
    recalculate_variant_totals(test)
    now = timezone.now()
    test.status = ABTest.STATUS_CANCELLED
    test.completed_at = now
    test.next_action_at = None
    test.state_changed_at = now
    test.save(update_fields=["status", "completed_at", "next_action_at", "state_changed_at", "updated_at"])
    log_event(test, "cancelled", "Тест отменён пользователем")
    return archive_test(test)


def restore_original_gallery(test):
    if not test.original_media:
        raise ABTestError("Исходная галерея не сохранена")
    if test.status in ABTest.ACTIVE_STATUSES and test.status != ABTest.STATUS_PAUSED:
        mark_open_interval_invalid(test, "original_restored")
        recalculate_variant_totals(test)
        transition_test(
            test,
            ABTest.STATUS_PAUSED,
            message="Тест приостановлен перед восстановлением исходной галереи",
        )
    restore_gallery_order(test)
    log_event(test, "original_restored", "Исходная галерея отправлена в Wildberries")
    return test


def install_variant(test, variant_id):
    try:
        variant = test.variants.get(id=variant_id)
    except ABTestVariant.DoesNotExist as exc:
        raise ABTestError("Вариант не найден", status_code=404) from exc
    if test.status in ABTest.ACTIVE_STATUSES and test.status != ABTest.STATUS_PAUSED:
        mark_open_interval_invalid(test, "manual_variant_install")
        recalculate_variant_totals(test)
        transition_test(
            test,
            ABTest.STATUS_PAUSED,
            message="Тест приостановлен перед ручной установкой варианта",
        )
    upload_variant_image(test, variant)
    log_event(test, "variant_installed", f"Вариант «{variant.name}» отправлен в Wildberries вручную")
    return variant
