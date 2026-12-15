from celery import shared_task
from .models import Statics
from api_tokens.models import UserWBToken
from catalog.models import MarketplaceCabinet
from catalog.services import normalized_article_ids
import datetime
import logging
import uuid
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from contextvars import ContextVar
from functools import wraps
from io import BytesIO
import pandas as pd
import zipfile
from django.db import transaction
import asyncio
import aiohttp
from asgiref.sync import sync_to_async
from celery.exceptions import MaxRetriesExceededError
import time
from django.core.cache import cache
from django.utils import timezone
from common.wb_api import (
    acquire_wb_api_slot_async,
    get_wb_cached_response,
    inspect_wb_token_permissions,
    is_demo_token,
    observe_wb_api_response,
    set_wb_cached_response,
    wb_authorization_headers,
    wb_retry_after,
    wb_token_access_profile,
    wb_cache_ttl,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('statistics_app.tasks')

url_all_campaigns = 'https://advert-api.wildberries.ru/adv/v1/promotion/count' # GET
url_info_campaign_nmID = 'https://advert-api.wildberries.ru/api/advert/v3/adverts' # GET
url_info_campaign_stats = 'https://advert-api.wildberries.ru/adv/v3/fullstats' # GET
url_create_report = 'https://seller-analytics-api.wildberries.ru/api/v2/nm-report/downloads' # POST
url_orders = 'https://statistics-api.wildberries.ru/api/v1/supplier/orders' # GET
url_sales = 'https://statistics-api.wildberries.ru/api/v1/supplier/sales' # GET
url_product_cart_list = 'https://content-api.wildberries.ru/content/v2/get/cards/list' # POST
url_products_history = 'https://seller-analytics-api.wildberries.ru/api/analytics/v3/sales-funnel/products/history'  # POST
url_advert_expenses = 'https://advert-api.wildberries.ru/adv/v1/upd' # GET


class WBSyncRequestError(Exception):
    """A WB source required by the token could not be synchronized."""


class WBSyncAuthorizationError(WBSyncRequestError):
    """WB rejected or revoked the token."""


class WBSyncConfigurationError(WBSyncRequestError):
    """The configured WB endpoint or payload is no longer accepted."""


_wb_sync_request_failures = ContextVar("wb_sync_request_failures", default=None)


def _record_wb_sync_failure(url, *, status=None, message="", retryable=False):
    failures = _wb_sync_request_failures.get()
    if failures is None:
        return
    failures.append(
        {
            "url": str(url),
            "status": int(status) if status is not None else None,
            "message": str(message or "")[:500],
            "retryable": bool(retryable),
        }
    )


def _raise_for_wb_sync_failures():
    failures = _wb_sync_request_failures.get() or []
    if not failures:
        return

    statuses = {failure["status"] for failure in failures}
    failed_sources = ", ".join(
        sorted({failure["url"].split("?", 1)[0] for failure in failures})
    )
    if statuses & {401, 403}:
        raise WBSyncAuthorizationError(
            "WB отклонил авторизацию токена. Проверьте, что Basic Token не отозван "
            "и содержит нужные категории доступа."
        )
    if statuses & {400, 404, 405, 422}:
        raise WBSyncConfigurationError(
            f"WB отклонил запрос синхронизации для источников: {failed_sources}"
        )
    raise WBSyncRequestError(
        f"Источники WB временно недоступны: {failed_sources}"
    )

def _extract_wb_error_message(result, status=None):
    parts = []
    if status and status >= 400:
        parts.append(str(status))

    if isinstance(result, dict):
        for key in ('error', 'title', 'detail', 'status', 'statusText', 'message', 'body'):
            value = result.get(key)
            if value not in (None, ''):
                parts.append(str(value))
    elif isinstance(result, (bytes, bytearray)):
        body = result.decode('utf-8', errors='replace')
        if body:
            parts.append(body[:500])
    elif isinstance(result, str):
        parts.append(result[:500])

    if not parts:
        return ''

    message = ' | '.join(parts)
    if status and status >= 400 and isinstance(result, dict):
        return message

    lowered = message.lower()
    if any(marker in lowered for marker in ('too many requests', 'unauthorized', 'forbidden', 'invalid token')):
        return message
    return ''

async def make_async_request(session, url, headers, data=None, method='GET', expect_json=True, params=None, max_retries=3):
    """
    Улучшенная версия с повторными попытками для временных ошибок
    """
    token_value = (headers or {}).get('Authorization', '')
    from common.wb_campaigns import campaign_request_params, campaign_response
    params = campaign_request_params(url, params)
    from common.wb_transport import wb_transport_url
    transport_url = wb_transport_url(url, token_value)
    request_headers = wb_authorization_headers(token_value, headers)
    cache_ttl = wb_cache_ttl(method, url)
    if cache_ttl > 0:
        cached = get_wb_cached_response(
            method,
            url,
            token_value,
            params=params,
            json_body=data,
            expect_json=expect_json,
        )
        if cached is not None:
            return cached

    for attempt in range(max_retries):
        try:
            await acquire_wb_api_slot_async(url, token_value)
            if cache_ttl > 0:
                cached = get_wb_cached_response(
                    method,
                    url,
                    token_value,
                    params=params,
                    json_body=data,
                    expect_json=expect_json,
                )
                if cached is not None:
                    return cached
            if method.upper() == 'POST':
                async with session.post(transport_url, headers=request_headers, json=data, timeout=aiohttp.ClientTimeout(total=30), allow_redirects=transport_url == url) as response:
                    response_status = response.status
                    response_headers = dict(response.headers)
                    if expect_json:
                        try:
                            result = await response.json(content_type=None)
                        except Exception:
                            result = {'status': response_status, 'body': await response.text()}
                    else:
                        result = await response.read()
            else:
                async with session.get(transport_url, headers=request_headers, params=params, timeout=aiohttp.ClientTimeout(total=30), allow_redirects=transport_url == url) as response:
                    response_status = response.status
                    response_headers = dict(response.headers)
                    if expect_json:
                        try:
                            result = await response.json(content_type=None)
                        except Exception:
                            result = {'status': response_status, 'body': await response.text()}
                    else:
                        result = await response.read()
            
            observe_wb_api_response(url, token_value, response_headers, response_status)

            # Проверяем на наличие ошибок в ответе
            error_msg = _extract_wb_error_message(result, response_status)
            if error_msg:
                if response_status == 429:
                    stale = get_wb_cached_response(
                        method,
                        url,
                        token_value,
                        params=params,
                        json_body=data,
                        expect_json=expect_json,
                        stale=True,
                    )
                    if stale is not None:
                        logger.warning("WB API %s %s returned 429, serving stale cache", method, url)
                        return stale
                if should_retry_for_error(error_msg):
                    if attempt < max_retries - 1:
                        wait_time = (
                            wb_retry_after(response_headers)
                            if response_status == 429
                            else min(2 ** attempt, 30)
                        )
                        logger.warning(f"WB API retry {attempt + 1}/{max_retries} for {url}: {error_msg}")
                        await asyncio.sleep(wait_time)
                        continue
                    else:
                        logger.error(f"WB API error after {max_retries} attempts for {url}: {error_msg}")
                        _record_wb_sync_failure(
                            url,
                            status=response_status,
                            message=error_msg,
                            retryable=True,
                        )
                        return None
                else:
                    # Критическая ошибка, не повторяем
                    logger.error(f"Non-retryable WB API error for {url}: {error_msg}")
                    _record_wb_sync_failure(
                        url,
                        status=response_status,
                        message=error_msg,
                        retryable=False,
                    )
                    return None
            
            if expect_json:
                result = campaign_response(url, result)
            if cache_ttl > 0:
                set_wb_cached_response(
                    method,
                    url,
                    token_value,
                    result,
                    params=params,
                    json_body=data,
                    expect_json=expect_json,
                    response_headers=response_headers,
                )
            return result
            
        except (aiohttp.ClientError, asyncio.TimeoutError, ConnectionError) as e:
            if attempt < max_retries - 1 and should_retry_for_error(str(e)):
                wait_time = 2 ** attempt  # Экспоненциальная задержка
                logger.warning(f"Повтор {attempt + 1}/{max_retries} для {url} через {wait_time}сек: {e}")
                await asyncio.sleep(wait_time)
                continue
            else:
                logger.error(f"Async request error to {url} после {attempt + 1} попыток: {e}")
                _record_wb_sync_failure(
                    url,
                    message=e,
                    retryable=True,
                )
                return None
        except Exception as e:
            logger.error(f"Неожиданная ошибка в make_async_request для {url}: {e}")
            _record_wb_sync_failure(
                url,
                message=e,
                retryable=False,
            )
            return None
    
    return None

def get_optimal_batch_size(total_tokens):
    """Определяет оптимальный размер батча"""
    if total_tokens <= 5:
        return 1
    elif total_tokens <= 20:
        return 3
    elif total_tokens <= 50:
        return 5
    elif total_tokens <= 100:
        return 8
    else:
        return 10

def get_batch_processing_status():
    """Получает статус обработки батчей"""
    return cache.get('batch_processing_status', {})

def update_batch_processing_status(data):
    """Обновляет статус обработки батчей"""
    current_status = get_batch_processing_status()
    current_status.update(data)
    cache.set('batch_processing_status', current_status, 7200)  # 2 часа

@shared_task(bind=True, max_retries=3, default_retry_delay=300)
def process_users_in_batches(self, interval=1):
    """
    Улучшенная версия обработки пользователей батчами с повторными попытками
    """
    try:
        # Проверяем, не запущена ли уже обработка
        current_status = get_batch_processing_status()
        if current_status.get('is_running'):
            logger.warning("Обработка батчей уже запущена, пропускаем")
            return "Already running"

        # Получаем активные токены
        active_tokens = UserWBToken.objects.filter(
            is_active=True,
            deleted_at__isnull=True,
        ).only(
            "id",
            "wb_api_token",
            "token_permissions",
            "token_read_only",
            "last_auth_error",
        )
        active_token_ids = [
            token.id
            for token in active_tokens.iterator()
            if not is_demo_token(token)
            and wb_token_access_profile(token)["data_sync_allowed"]
        ]
        
        if not active_token_ids:
            logger.info("Нет активных токенов для обработки")
            return "No active tokens"
        
        # Инициализируем статус обработки
        total_tokens = len(active_token_ids)
        batch_size = get_optimal_batch_size(total_tokens)
        total_batches = (total_tokens + batch_size - 1) // batch_size
        
        update_batch_processing_status({
            'is_running': True,
            'started_at': timezone.now().isoformat(),
            'total_tokens': total_tokens,
            'total_batches': total_batches,
            'processed_batches': 0,
            'processed_tokens': 0,
            'current_batch': 0,
            'last_update': timezone.now().isoformat()
        })
        
        logger.info(f"Обработка {total_tokens} токенов в {total_batches} батчах по {batch_size}")
        
        # Обрабатываем батчи
        successful_batches = 0
        failed_batches = 0
        
        for batch_num, i in enumerate(range(0, total_tokens, batch_size), 1):
            batch = active_token_ids[i:i + batch_size]
            current_batch_size = len(batch)
            
            logger.info(f"Батч {batch_num}/{total_batches}: {current_batch_size} токенов")
            
            try:
                # Запускаем задачи для токенов в батче
                batch_results = []
                for token_id in batch:
                    result = process_single_user_token.apply_async(
                        args=[token_id, interval],
                        countdown=min(60, batch_num * 5),
                        retry=True,
                        retry_policy={
                            'max_retries': 3,
                            'interval_start': 60,
                            'interval_step': 60,
                            'interval_max': 300,
                        }
                    )
                    batch_results.append(result)
                
                # Обновляем статус
                update_batch_processing_status({
                    'current_batch': batch_num,
                    'processed_batches': batch_num,
                    'processed_tokens': min(i + batch_size, total_tokens),
                    'last_update': timezone.now().isoformat()
                })
                
                successful_batches += 1
                logger.info(f"Батч {batch_num} успешно поставлен в очередь")
                
            except Exception as e:
                failed_batches += 1
                logger.error(f"Ошибка в батче {batch_num}: {e}")
                
                # ✅ ДОБАВЛЕНО: Повторная попытка для критических ошибок батча
                if should_retry_for_error(str(e)) and batch_num <= total_batches:
                    logger.warning(f"Повторная попытка для батча {batch_num} из-за временной ошибки")
                    # Можно добавить дополнительную логику повторной обработки батча
                    # Например, поставить задачу на повтор этого конкретного батча
                    retry_batch_task.apply_async(
                        args=[batch, interval, batch_num],
                        countdown=300  # Через 5 минут
                    )
            
            # Динамическая задержка между батчами (уменьшенная)
            if i + batch_size < total_tokens:
                delay = min(30, 3 * batch_num)
                time.sleep(delay)
        
        # Финальный статус
        final_status = {
            'is_running': False,
            'completed_at': timezone.now().isoformat(),
            'successful_batches': successful_batches,
            'failed_batches': failed_batches,
            'success_rate': (successful_batches / total_batches * 50) if total_batches > 0 else 0
        }
        update_batch_processing_status(final_status)
        
        logger.info(f"Обработка завершена: {successful_batches}/{total_batches} батчей успешно")
        return f"Processed {successful_batches}/{total_batches} batches"
        
    except Exception as e:
        logger.error(f"Критическая ошибка в process_users_in_batches: {e}")
        
        # Сбрасываем статус при ошибке
        update_batch_processing_status({
            'is_running': False,
            'error': str(e),
            'failed_at': timezone.now().isoformat()
        })
        
        # ✅ УЛУЧШЕНО: Проверяем нужно ли повторять перед вызовом retry
        if should_retry_for_error(str(e)):
            raise self.retry(exc=e, countdown=300)
        else:
            logger.error(f"Критическая ошибка, повтор не требуется: {e}")
            return f"Failed with critical error: {e}"

@shared_task(bind=True, max_retries=3)
def retry_batch_task(self, batch_token_ids, interval, batch_num):
    """
    Задача для повторной обработки неудачного батча
    """
    try:
        logger.info(f"Повторная обработка батча {batch_num} с {len(batch_token_ids)} токенами")
        
        for token_id in batch_token_ids:
            try:
                process_single_user_token.apply_async(
                    args=[token_id, interval],
                    countdown=300,  # Задержка 5 минут
                    retry=True,
                    retry_policy={
                        'max_retries': 2,
                        'interval_start': 300,
                        'interval_step': 300,
                        'interval_max': 600,
                    }
                )
            except Exception as e:
                logger.error(f"Ошибка при повторной постановке задачи для токена {token_id}: {e}")
                continue
        
        return f"Retry batch {batch_num} scheduled"
        
    except Exception as e:
        logger.error(f"Ошибка в retry_batch_task для батча {batch_num}: {e}")
        if self.request.retries < self.max_retries and should_retry_for_error(str(e)):
            raise self.retry(exc=e, countdown=600)
        return f"Failed to retry batch {batch_num}"

@shared_task
def get_batch_processing_metrics():
    """
    Задача для получения метрик обработки батчей
    """
    status = get_batch_processing_status()
    
    metrics = {
        'is_running': status.get('is_running', False),
        'total_tokens': status.get('total_tokens', 0),
        'processed_tokens': status.get('processed_tokens', 0),
        'total_batches': status.get('total_batches', 0),
        'processed_batches': status.get('processed_batches', 0),
        'progress_percentage': 0,
        'success_rate': status.get('success_rate', 0),
        'last_update': status.get('last_update'),
    }
    
    if metrics['total_tokens'] > 0:
        metrics['progress_percentage'] = round(
            (metrics['processed_tokens'] / metrics['total_tokens']) * 50, 2
        )
    
    return metrics

@shared_task
def cleanup_stale_batch_status():
    """
    Очистка устаревших статусов обработки
    """
    status = get_batch_processing_status()
    if status.get('is_running'):
        last_update = status.get('last_update')
        if last_update:
            last_update_dt = timezone.datetime.fromisoformat(last_update)
            if timezone.now() - last_update_dt > timezone.timedelta(hours=2):
                logger.warning("Обнаружен зависший статус обработки, сбрасываем")
                update_batch_processing_status({
                    'is_running': False,
                    'stale_cleaned_at': timezone.now().isoformat()
                })

@shared_task(bind=True, max_retries=3)  # ✅ ИСПРАВЛЕНО: Добавлены bind и max_retries
def process_all_users_advertising_stats(self, interval=1, token_id=None):
    """
    Основная задача для обработки статистики рекламы всех пользователей с повторными попытками
    """
    try:
        # Получаем всех активных пользователей с активными токенами
        if token_id:
            try:
                token = UserWBToken.objects.select_related('user').get(id=token_id, is_active=True)
                active_tokens = [token]
            except UserWBToken.DoesNotExist:
                logger.warning(f"Токен с ID {token_id} не найден или не активен")
                return f"Token {token_id} not found"
        else:
            active_tokens = UserWBToken.objects.filter(is_active=True).select_related('user')
        
        if not active_tokens:
            logger.info("Нет активных токенов для обработки")
            return "No active tokens"
        
        logger.info(f"Найдено {len(active_tokens)} активных токенов для обработки")
        
        successful_tasks = 0
        failed_tasks = 0
        
        for token in active_tokens:
            try:
                # Запускаем задачу с поддержкой повторных попыток
                process_single_user_token.apply_async(
                    args=[token.id, interval],
                    retry=True,
                    retry_policy={
                        'max_retries': 5,
                        'interval_start': 3600,
                        'interval_step': 3600,
                        'interval_max': 3600,
                    }
                )
                successful_tasks += 1
                logger.info(f"Задача для токена {token.token_name} пользователя {token.user.username} поставлена в очередь")
                
            except Exception as e:
                failed_tasks += 1
                logger.error(f"Ошибка при постановке задачи для токена {token.id}: {e}")
                
                # ✅ ДОБАВЛЕНО: Повторная попытка поставить задачу для токена
                if should_retry_for_error(str(e)):
                    logger.warning(f"Повторная попытка поставить задачу для токена {token.id}")
                    try:
                        process_single_user_token.apply_async(
                            args=[token.id, interval],
                            countdown=300,  # Через 5 минут
                            retry=True,
                            retry_policy={
                                'max_retries': 3,
                                'interval_start': 300,
                                'interval_step': 300,
                                'interval_max': 600,
                            }
                        )
                        logger.info(f"Повторная задача для токена {token.id} поставлена в очередь")
                    except Exception as retry_error:
                        logger.error(f"Ошибка при повторной постановке задачи для токена {token.id}: {retry_error}")
        
        result = f"Successfully scheduled {successful_tasks} tasks, failed {failed_tasks}"
        logger.info(result)
        return result
    
    except Exception as e:
        logger.error(f"Ошибка в process_all_users_advertising_stats: {e}")
        
        # ✅ ДОБАВЛЕНО: Повторная попытка для всей задачи
        if self.request.retries < self.max_retries and should_retry_for_error(str(e)):
            logger.warning(f"Повторная попытка process_all_users_advertising_stats ({self.request.retries + 1}/{self.max_retries})")
            raise self.retry(exc=e, countdown=300)
        else:
            logger.error(f"Превышено количество попыток для process_all_users_advertising_stats")
            return f"Failed after {self.max_retries} retries: {e}"

def mark_initial_sync_running(token):
    if token.initial_sync_status not in {"pending", "running"}:
        return False
    now = timezone.now()
    UserWBToken.objects.filter(id=token.id).update(
        initial_sync_status="running",
        initial_sync_error="",
        initial_sync_started_at=token.initial_sync_started_at or now,
        initial_sync_completed_at=None,
    )
    token.initial_sync_status = "running"
    token.initial_sync_started_at = token.initial_sync_started_at or now
    return True


def mark_initial_sync_completed(token):
    if token.initial_sync_status not in {"pending", "running"}:
        return
    UserWBToken.objects.filter(id=token.id).update(
        initial_sync_status="completed",
        initial_sync_error="",
        initial_sync_completed_at=timezone.now(),
    )
    token.initial_sync_status = "completed"


def mark_cabinet_sync_completed(token):
    """Record a successful daily data sync, not only a catalog refresh."""
    now = timezone.now()
    cabinet_ids = list(
        MarketplaceCabinet.objects.filter(token_id=token.id).values_list("id", flat=True)
    )
    updated = MarketplaceCabinet.objects.filter(id__in=cabinet_ids).update(
        last_synced_at=now,
        status="ready",
    )
    if cabinet_ids:
        from workspaces.models import Notification

        Notification.objects.filter(
            kind__in=[f"cabinet_stale_{cabinet_id}" for cabinet_id in cabinet_ids],
            status__in=("new", "read"),
        ).update(status="resolved", resolved_at=now)
    return updated


def mark_initial_sync_failed(token, error):
    if token.initial_sync_status not in {"pending", "running"}:
        return
    UserWBToken.objects.filter(id=token.id).update(
        initial_sync_status="failed",
        initial_sync_error=str(error)[:4000],
        initial_sync_completed_at=timezone.now(),
    )
    token.initial_sync_status = "failed"


def exclusive_token_sync(func):
    """Do not let manual, daily and retry jobs query WB for one token together."""

    @wraps(func)
    def wrapped(task, token_id, *args, **kwargs):
        lock_key = f"wb_sync:token:{token_id}"
        owner = str(uuid.uuid4())
        if not cache.add(lock_key, owner, timeout=30 * 60):
            logger.info("WB sync for token %s is already running; duplicate task skipped", token_id)
            return f"Already running for token {token_id}"
        try:
            return func(task, token_id, *args, **kwargs)
        finally:
            if cache.get(lock_key) == owner:
                cache.delete(lock_key)

    return wrapped


@shared_task(bind=True, max_retries=5, default_retry_delay=3600)
@exclusive_token_sync
def process_single_user_token(self, token_id, interval, date_from=None, date_to=None):
    """
    Обрабатывает статистику для одного токена пользователя с повторными попытками
    """
    try:
        token = UserWBToken.objects.select_related('user').get(id=token_id, is_active=True)
        user = token.user
        mark_initial_sync_running(token)

        if not user.has_active_subscription():
            logger.warning(f"У пользователя {user.username} нет активной подписки, пропускаем обработку токена {token.token_name}")
            mark_initial_sync_failed(token, "У пользователя нет активной подписки")
            return f"Пропущено - нет активной подписки у пользователя {user.username}"

        wb_api_token = token.wb_api_token
        has_jem = getattr(token, 'has_jem', False)
        permission_info = inspect_wb_token_permissions(wb_api_token)
        token_permissions = list(permission_info["categories"])
        token_expires_at = (
            datetime.datetime.fromtimestamp(
                permission_info["expires_at"],
                tz=datetime.timezone.utc,
            )
            if permission_info["expires_at"]
            else None
        )
        UserWBToken.objects.filter(id=token.id).update(
            token_permissions=token_permissions,
            token_read_only=permission_info["read_only"],
            token_type=permission_info["token_type"],
            token_expires_at=token_expires_at,
        )
        token.token_permissions = token_permissions
        token.token_read_only = permission_info["read_only"]
        token.token_type = permission_info["token_type"]
        token.token_expires_at = token_expires_at
        
        logger.info(f"Обработка токена {token.token_name} для пользователя {user.username}")
        
        if not token.token_name:
            logger.warning(f"У пользователя {user.username} нет имени токена")
            return f"No token name for user {user.username}"
        
        user_articles = normalized_article_ids(token)
        if not user_articles:
            logger.warning(f"У пользователя {user.username} нет артикулов для токена {token.token_name}")
            mark_initial_sync_completed(token)
            return f"No articles for user {user.username}"
        
        # Запускаем асинхронную обработку через asyncio.run
        try:
            success = asyncio.run(
                process_user_advertising_data_async(
                    user,
                    wb_api_token,
                    user_articles,
                    token_id,
                    token.token_name,
                    interval,
                    has_jem,
                    token_permissions=token_permissions,
                    date_from=date_from,
                    date_to=date_to,
                )
            )
            
            if success:
                logger.info(f"Успешно обработана статистика для пользователя {user.username}")
                UserWBToken.objects.filter(id=token.id).update(last_auth_error="")
                token.last_auth_error = ""
                mark_initial_sync_completed(token)
                mark_cabinet_sync_completed(token)
                return f"Success for user {user.username}"
            else:
                logger.error(f"Ошибка при обработке статистики для пользователя {user.username}")
                # Повторный запуск при ошибке
                raise Exception(f"Ошибка обработки данных для пользователя {user.username}")
                
        except RuntimeError as e:
            if "asyncio.run() cannot be called from a running event loop" in str(e):
                # Если уже в event loop, используем существующий
                loop = asyncio.get_event_loop()
                success = loop.run_until_complete(
                    process_user_advertising_data_async(
                        user,
                        wb_api_token,
                        user_articles,
                        token_id,
                        token.token_name,
                        interval,
                        has_jem,
                        token_permissions=token_permissions,
                        date_from=date_from,
                        date_to=date_to,
                    )
                )
                
                if not success:
                    raise Exception(f"Ошибка обработки данных для пользователя {user.username}")
                else:
                    UserWBToken.objects.filter(id=token.id).update(last_auth_error="")
                    token.last_auth_error = ""
                    mark_initial_sync_completed(token)
                    mark_cabinet_sync_completed(token)
                    return f"Success for user {user.username} (existing loop)"
            else:
                # Повторный запуск при других ошибках asyncio
                raise self.retry(exc=e, countdown=3600)
            
    except UserWBToken.DoesNotExist:
        logger.warning(f"Токен с ID {token_id} не найден или не активен")
        return f"Token {token_id} not found"

    except WBSyncAuthorizationError as e:
        message = str(e)
        logger.error("WB authorization failed for token %s: %s", token_id, message)
        if 'token' in locals():
            UserWBToken.objects.filter(id=token.id).update(last_auth_error=message)
            token.last_auth_error = message
            mark_initial_sync_failed(token, message)
        update_failed_token_metric(token_id)
        return f"Authorization failed for token {token_id}: {message}"

    except WBSyncConfigurationError as e:
        logger.error("WB sync configuration failed for token %s: %s", token_id, e)
        if 'token' in locals():
            mark_initial_sync_failed(token, e)
        update_failed_token_metric(token_id)
        return f"Configuration error for token {token_id}: {e}"

    except WBSyncRequestError as e:
        logger.warning("Temporary WB sync failure for token %s: %s", token_id, e)
        if self.request.retries >= self.max_retries:
            update_failed_token_metric(token_id, max_retries=True)
            if 'token' in locals():
                mark_initial_sync_failed(token, e)
            return f"Max retries exceeded for token {token_id}"
        retry_delay = min(600, 60 * (2 ** self.request.retries))
        raise self.retry(exc=e, countdown=retry_delay)
        
    except Exception as e:
        logger.error(f"Ошибка в process_single_user_token для токена {token_id}: {e}")
        
        # Улучшенная логика повторных попыток
        try:
            if should_retry_for_error(str(e)):
                if self.request.retries >= self.max_retries:
                    logger.error(f"Превышено максимальное количество попыток для токена {token_id}")
                    update_failed_token_metric(token_id, max_retries=True)
                    send_admin_notification(token_id, str(e))
                    if 'token' in locals():
                        mark_initial_sync_failed(token, e)
                    return f"Max retries exceeded for token {token_id}"
                retry_delay = min(600, 60 * (2 ** self.request.retries))  # Экспоненциальная задержка
                logger.warning(f"Повторный запуск через {retry_delay} сек (попытка {self.request.retries + 1}/{self.max_retries})")
                raise self.retry(exc=e, countdown=retry_delay)
            else:
                logger.error(f"Критическая ошибка для токена {token_id}, повтор не требуется: {e}")
                # Записываем в метрики
                update_failed_token_metric(token_id)
                if 'token' in locals():
                    mark_initial_sync_failed(token, e)
                return f"Critical error for token {token_id}: {e}"
                
        except MaxRetriesExceededError:
            logger.error(f"Превышено максимальное количество попыток для токена {token_id}")
            update_failed_token_metric(token_id, max_retries=True)
            send_admin_notification(token_id, str(e))
            if 'token' in locals():
                mark_initial_sync_failed(token, e)
            return f"Max retries exceeded for token {token_id}"
        
def update_failed_token_metric(token_id, max_retries=False):
    """Обновляет метрики неудачных обработок"""
    try:
        metric_key = f'token_failure_{token_id}'
        failures = cache.get(metric_key, 0) + 1
        cache.set(metric_key, failures, 86400)  # Храним сутки
        
        if max_retries:
            logger.error(f"Токен {token_id} достиг лимита повторных попыток. Всего failures: {failures}")
    except Exception as e:
        logger.error(f"Ошибка при обновлении метрик токена: {e}")
        
def should_retry_for_error(error_message):
    """
    Определяет, нужно ли повторять задачу для данной ошибки на основе кодов и типов ошибок WB API
    """
    if not isinstance(error_message, str):
        error_message = str(error_message)
    
    error_message = error_message.lower()
    
    # Ошибки, для которых НЕ нужно повторять (критические)
    non_retry_errors = [
        # Коды ошибок
        '400', '401', '403', '404', '405', '422',
        # Текстовые описания
        'invalid token',
        'unauthorized',
        'authentication failed',
        'token not found',
        'user not found',
        'не найдено',
        'не найден',
        'не активен',
        'malformed',
        'base64 decode',
        'signature',
        # Структурные ошибки токена
        'token problem',
        'could not base64 decode',
        'illegal base64 data',
        'no active tokens',
        'token not found or not active',
        'method not allowed',
        'allowed methods',
    ]
    
    # Ошибки, для которых нужно повторять (временные)
    retry_errors = [
        # Коды ошибок
        '429', '500', '502', '503', '504',
        # Текстовые описания
        'timeout',
        'connection error',
        'server error',
        'gateway error',
        'rate limit',
        'too many requests',
        'limited by',
        'временная ошибка',
        'network error',
        'service unavailable',
        'internal server error',
        'connection reset',
        'connection aborted',
        'ssl error',
        'certificate error',
        'request timeout'
    ]
    
    # Проверяем HTTP коды ошибок в сообщении
    import re
    http_codes = re.findall(r'\b(\d{3})\b', error_message)
    for code in http_codes:
        if code in ['429', '500', '502', '503', '504']:
            return True
        if code in ['400', '401', '403', '404', '422']:
            return False
    
    # Проверяем, является ли ошибка не повторяемой
    for non_retry in non_retry_errors:
        if non_retry in error_message:
            logger.warning(f"Критическая ошибка, повтор не требуется: {error_message}")
            return False
    
    # Проверяем, является ли ошибка повторяемой
    for retry in retry_errors:
        if retry in error_message:
            logger.info(f"Временная ошибка, требуется повтор: {error_message}")
            return True
    
    # По умолчанию повторяем для неизвестных ошибок (на случай временных проблем)
    logger.warning(f"Неизвестная ошибка, повтор по умолчанию: {error_message}")
    return True

def send_admin_notification(token_id, error_message):
    """
    Отправляет уведомление администратору о критической ошибке
    """
    try:
        # Логируем критическую ошибку
        logger.critical(f"КРИТИЧЕСКАЯ ОШИБКА: Превышено количество попыток для токена {token_id}. Ошибка: {error_message}")
        
        # Здесь можно добавить отправку email, сообщения в телеграм и т.д.
        # Например:
        # send_email_to_admin(f"Ошибка обработки токена {token_id}", error_message)
        
    except Exception as e:
        logger.error(f"Ошибка при отправке уведомления администратору: {e}")

def resolve_sync_period(interval, *, date_from=None, date_to=None, today=None):
    """Resolve an immutable backfill start and grow its end through yesterday."""
    today = today or timezone.localdate()
    yesterday = today - datetime.timedelta(days=1)
    if date_from and date_to:
        requested_start = datetime.date.fromisoformat(str(date_from))
        datetime.date.fromisoformat(str(date_to))  # Validate the queued boundary.
        requested_end = yesterday
        if requested_start > requested_end:
            raise ValueError("Период синхронизации пропущенных данных некорректен")
        return requested_start.isoformat(), requested_end.isoformat()

    day_for_start = today - datetime.timedelta(days=interval)
    return day_for_start.isoformat(), yesterday.isoformat()


async def process_user_advertising_data_async(
    user,
    wb_api_token,
    user_articles,
    token_id,
    token_name,
    interval=1,
    has_jem=True,
    *,
    token_permissions=None,
    date_from=None,
    date_to=None,
):
    """Асинхронная версия обработки данных с улучшенной проверкой критических данных"""
    failure_context = _wb_sync_request_failures.set([])
    try:
        if not user_articles:
            logger.warning(f"Нет артикулов для обработки у пользователя {user.username}")
            return True
        
        headers_advertisings = {'Authorization': wb_api_token}
        permissions = set(token_permissions or [])
        can_read_analytics = "Аналитика" in permissions
        can_read_statistics = "Статистика" in permissions
        can_read_promotion = "Продвижение" in permissions
        can_read_content = "Контент" in permissions
        
        date_start_str, date_end_str = resolve_sync_period(
            interval,
            date_from=date_from,
            date_to=date_to,
        )
        
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session:
            try:
                # Параллельное выполнение независимых запросов с повторными попытками
                orders_task = (
                    get_orders_data_async_with_retry(date_start_str, headers_advertisings, session)
                    if can_read_statistics
                    else asyncio.sleep(0, result=[])
                )
                sales_task = (
                    get_sales_data_async_with_retry(date_start_str, headers_advertisings, session)
                    if can_read_statistics
                    else asyncio.sleep(0, result=[])
                )
                expenses_task = (
                    get_advert_data_async_with_retry(
                        date_start_str,
                        date_end_str,
                        headers_advertisings,
                        session,
                    )
                    if can_read_promotion
                    else asyncio.sleep(0, result=[])
                )
                campaigns_task = (
                    make_async_request(
                        session,
                        url_all_campaigns,
                        headers_advertisings,
                        None,
                        'GET',
                        max_retries=3,
                    )
                    if can_read_promotion
                    else asyncio.sleep(0, result={"adverts": []})
                )
                
                orders_data, sales_data, all_campaigns_response, expenses_data = await asyncio.gather(
                    orders_task, sales_task, campaigns_task, expenses_task,
                    return_exceptions=True  # ✅ ДОБАВЛЕНО: Обрабатываем исключения в gather
                )
                
                # Обработка исключений из gather
                if isinstance(orders_data, BaseException):
                    logger.error(f"Ошибка получения заказов: {orders_data}")
                    orders_data = []
                if isinstance(sales_data, BaseException):
                    logger.error(f"Ошибка получения продаж: {sales_data}")
                    sales_data = []
                if isinstance(all_campaigns_response, BaseException):
                    logger.error(f"Ошибка получения кампаний: {all_campaigns_response}")
                    all_campaigns_response = None
                if isinstance(expenses_data, BaseException):
                    logger.error(f"Ошибка получения заказов: {orders_data}")
                    expenses_data = []
                
                # 🔧 ИСПРАВЛЕНИЕ: Улучшенная проверка критических данных
                critical_data_missing = await check_critical_data_missing(
                    orders_data, sales_data, expenses_data, all_campaigns_response, user.username
                )
                
                if critical_data_missing:
                    logger.info(
                        "За выбранный период у пользователя %s нет строк; проверяем статусы ответов WB",
                        user.username,
                    )
                
                # Исправление: проверяем orders_data
                if not orders_data:
                    logger.info("За выбранный период WB не вернул строк заказов")
                    orders_data = []
                
                if not sales_data:
                    logger.info("За выбранный период WB не вернул строк продаж")
                    sales_data = []
                
                if not isinstance(all_campaigns_response, dict) or 'adverts' not in all_campaigns_response:
                    logger.error("Ошибка получения кампаний")
                    all_campaigns_response = {'adverts': []}
                    
                if not isinstance(all_campaigns_response.get('adverts'), list):
                    all_campaigns_response['adverts'] = []

                all_campaigns_list = all_campaigns_response.get('adverts', [])
                logger.info(f"all_campaigns_list: {len(all_campaigns_list)} видов кампаний")
                
                # Фильтрация кампаний
                search_advertIds, rack_advertIds = await filter_campaigns_by_user_articles(
                    all_campaigns_list, user_articles, headers_advertisings, session
                )
                
                logger.info(f"search_advertIds: {len(search_advertIds)}, rack_advertIds: {len(rack_advertIds)}")
                
                if not search_advertIds and not rack_advertIds:
                    logger.warning("Нет подходящих кампаний для артикулов пользователя")
                    # Это не критическая ошибка - продолжаем обработку для других данных
                    pass
                
                # Параллельно получаем остальные данные с обработкой исключений
                stats_task = (
                    get_campaigns_stats_async_with_retry(
                        search_advertIds,
                        rack_advertIds,
                        date_start_str,
                        date_end_str,
                        headers_advertisings,
                        session,
                    )
                    if can_read_promotion
                    else asyncio.sleep(0, result=[])
                )
                search_task = (
                    make_batched_requests_async_with_retry(
                        url_info_campaign_nmID,
                        search_advertIds,
                        headers_advertisings,
                        session,
                    )
                    if can_read_promotion
                    else asyncio.sleep(0, result=[])
                )
                rack_task = (
                    make_batched_requests_async_with_retry(
                        url_info_campaign_nmID,
                        rack_advertIds,
                        headers_advertisings,
                        session,
                    )
                    if can_read_promotion
                    else asyncio.sleep(0, result=[])
                )
                cart_task = (
                    get_product_cart_list_async_with_retry(headers_advertisings, session)
                    if can_read_content
                    else asyncio.sleep(0, result={})
                )

                if can_read_analytics and has_jem:
                # Используем официальный отчет для подписчиков "Джем"
                    report_task = create_and_get_report_async_with_retry(date_start_str, date_end_str, headers_advertisings, session)
                elif can_read_analytics:
                    # Используем альтернативный метод для пользователей без "Джем"
                    report_task = asyncio.create_task(
                        get_sales_funnel_alternative_async(user_articles, date_start_str, date_end_str, headers_advertisings, session)
                    )
                else:
                    report_task = asyncio.sleep(0, result=[])
                
                campaign_stats, search_campaign, rack_campaign, report_data, product_cart_list = await asyncio.gather(
                    stats_task, search_task, rack_task, report_task, cart_task,
                    return_exceptions=True
                )
                
                # Обработка исключений в отдельных задачах
                if isinstance(campaign_stats, Exception):
                    logger.error(f"Ошибка получения статистики: {campaign_stats}")
                    campaign_stats = []
                if isinstance(search_campaign, Exception):
                    logger.error(f"Ошибка поисковых кампаний: {search_campaign}")
                    search_campaign = []
                if isinstance(rack_campaign, Exception):
                    logger.error(f"Ошибка кампаний на полке: {rack_campaign}")
                    rack_campaign = []
                if isinstance(report_data, Exception):
                    logger.error(f"Ошибка отчета: {report_data}")
                    report_data = None
                if isinstance(product_cart_list, Exception):
                    logger.error(f"Ошибка карточек товаров: {product_cart_list}")
                    product_cart_list = {}
                
                logger.info(f"campaign_stats: {len(campaign_stats) if campaign_stats else 0}")
                logger.info(f"search_campaign: {len(search_campaign) if search_campaign else 0}")
                logger.info(f"rack_campaign: {len(rack_campaign) if rack_campaign else 0}")
                logger.info(f"report_data: {len(report_data) if report_data and isinstance(report_data, list) else 0}")
                logger.info(f"product_cart_list: {len(product_cart_list) if product_cart_list else 0}")
                
                # 🔧 Дополнительная проверка: есть ли хоть какие-то данные для сохранения
                has_any_data_for_saving = (
                    (campaign_stats and len(campaign_stats) > 0) or
                    (report_data and len(report_data) > 0) or
                    (orders_data and len(orders_data) > 0) or
                    (sales_data and len(sales_data) > 0) or
                    (expenses_data and len(expenses_data) > 0)
                )
                
                if not has_any_data_for_saving:
                    _raise_for_wb_sync_failures()
                    logger.info(
                        "WB успешно вернул пустые данные для доступных категорий пользователя %s",
                        user.username,
                    )
                    return True
                
                advert_expenses = process_advert_expenses(expenses_data)

                # Расчет SPP
                avg_spp_by_date_article = calculate_avg_spp(orders_data)
                logger.info(f"avg_spp_by_date_article: {len(avg_spp_by_date_article)} записей")
                
                # Расчет выкупов из данных о продажах
                buyouts_by_date_article = calculate_buyouts_from_sales(sales_data)
                logger.info(f"buyouts_by_date_article: {len(buyouts_by_date_article)} записей")
                
                # Сохранение в БД - теперь асинхронно
                success = await save_user_stats_to_db_async(
                    campaign_stats, search_campaign, rack_campaign, report_data,
                    avg_spp_by_date_article, product_cart_list, token_name, user.id, token_id,
                    date_start_str, date_end_str, buyouts_by_date_article, advert_expenses
                )

                _raise_for_wb_sync_failures()
                return success
            
            finally:
                await session.close()
            
    except WBSyncRequestError:
        raise
    except Exception as e:
        logger.error(f"Ошибка в async обработке для пользователя {user.username}: {e}")
        return False
    finally:
        _wb_sync_request_failures.reset(failure_context)

# ✅ ДОБАВЛЕНО: Функции с повторными попытками для критических операций
async def get_orders_data_async_with_retry(date_from, headers, session, max_retries=3):
    """Асинхронно получает данные о заказах с повторными попытками"""
    for attempt in range(max_retries):
        try:
            orders_data = await get_orders_data_async(date_from, headers, session)
            if orders_data is not None:
                return orders_data
            elif attempt < max_retries - 1:
                wait_time = 60 * (2 ** attempt)
                logger.warning(f"Повтор {attempt + 1}/{max_retries} для заказов через {wait_time}сек")
                await asyncio.sleep(wait_time)
                continue
        except Exception as e:
            if attempt < max_retries - 1 and should_retry_for_error(str(e)):
                wait_time = 60 * (2 ** attempt)
                logger.warning(f"Повтор {attempt + 1}/{max_retries} для заказов через {wait_time}сек: {e}")
                await asyncio.sleep(wait_time)
                continue
            else:
                logger.error(f"Ошибка получения заказов после {attempt + 1} попыток: {e}")
                return []
    return []

async def get_sales_data_async_with_retry(date_from, headers, session, max_retries=3):
    """Асинхронно получает данные о продажах с повторными попытками"""
    for attempt in range(max_retries):
        try:
            sales_data = await get_sales_data_async(date_from, headers, session)
            if sales_data is not None:
                return sales_data
            elif attempt < max_retries - 1:
                wait_time = 60 * (2 ** attempt)
                logger.warning(f"Повтор {attempt + 1}/{max_retries} для продаж через {wait_time}сек")
                await asyncio.sleep(wait_time)
                continue
        except Exception as e:
            if attempt < max_retries - 1 and should_retry_for_error(str(e)):
                wait_time = 60 * (2 ** attempt)
                logger.warning(f"Повтор {attempt + 1}/{max_retries} для продаж через {wait_time}сек: {e}")
                await asyncio.sleep(wait_time)
                continue
            else:
                logger.error(f"Ошибка получения продаж после {attempt + 1} попыток: {e}")
                return []
    return []

async def get_campaigns_stats_async_with_retry(search_advertIds, rack_advertIds, date_start, date_end, headers, session, max_retries=2):
    """Асинхронно получает статистику кампаний с повторными попытками"""
    for attempt in range(max_retries):
        try:
            stats_data = await get_campaigns_stats_async(search_advertIds, rack_advertIds, date_start, date_end, headers, session)
            if stats_data is not None:
                return stats_data
            elif attempt < max_retries - 1:
                wait_time = 30 * (2 ** attempt)
                logger.warning(f"Повтор {attempt + 1}/{max_retries} для статистики кампаний через {wait_time}сек")
                await asyncio.sleep(wait_time)
                continue
        except Exception as e:
            if attempt < max_retries - 1 and should_retry_for_error(str(e)):
                wait_time = 30 * (2 ** attempt)
                logger.warning(f"Повтор {attempt + 1}/{max_retries} для статистики кампаний через {wait_time}сек: {e}")
                await asyncio.sleep(wait_time)
                continue
            else:
                logger.error(f"Ошибка получения статистики кампаний после {attempt + 1} попыток: {e}")
                return []
    return []

async def make_batched_requests_async_with_retry(url, advert_ids, headers, session, max_retries=2):
    """Выполняет батчевые запросы с повторными попытками"""
    for attempt in range(max_retries):
        try:
            results = await make_batched_requests_async(url, advert_ids, headers, session)
            if results is not None:
                return results
            elif attempt < max_retries - 1:
                wait_time = 30 * (2 ** attempt)
                logger.warning(f"Повтор {attempt + 1}/{max_retries} для батчевых запросов через {wait_time}сек")
                await asyncio.sleep(wait_time)
                continue
        except Exception as e:
            if attempt < max_retries - 1 and should_retry_for_error(str(e)):
                wait_time = 30 * (2 ** attempt)
                logger.warning(f"Повтор {attempt + 1}/{max_retries} для батчевых запросов через {wait_time}сек: {e}")
                await asyncio.sleep(wait_time)
                continue
            else:
                logger.error(f"Ошибка батчевых запросов после {attempt + 1} попыток: {e}")
                return []
    return []

async def create_and_get_report_async_with_retry(date_start, date_end, headers, session, max_retries=2):
    """Создание и получение отчета с повторными попытками"""
    for attempt in range(max_retries):
        try:
            report_data = await create_and_get_report_async(date_start, date_end, headers, session)
            if report_data is not None:
                return report_data
            elif attempt < max_retries - 1:
                wait_time = 60 * (2 ** attempt)
                logger.warning(f"Повтор {attempt + 1}/{max_retries} для отчета через {wait_time}сек")
                await asyncio.sleep(wait_time)
                continue
        except Exception as e:
            if attempt < max_retries - 1 and should_retry_for_error(str(e)):
                wait_time = 60 * (2 ** attempt)
                logger.warning(f"Повтор {attempt + 1}/{max_retries} для отчета через {wait_time}сек: {e}")
                await asyncio.sleep(wait_time)
                continue
            else:
                logger.error(f"Ошибка создания отчета после {attempt + 1} попыток: {e}")
                return None
    return None

async def get_product_cart_list_async_with_retry(headers, session, max_retries=2):
    """Получение списка карточек товаров с повторными попытками"""
    for attempt in range(max_retries):
        try:
            cart_data = await get_product_cart_list_async(headers, session)
            if cart_data is not None:
                return cart_data
            elif attempt < max_retries - 1:
                wait_time = 30 * (2 ** attempt)
                logger.warning(f"Повтор {attempt + 1}/{max_retries} для карточек товаров через {wait_time}сек")
                await asyncio.sleep(wait_time)
                continue
        except Exception as e:
            if attempt < max_retries - 1 and should_retry_for_error(str(e)):
                wait_time = 30 * (2 ** attempt)
                logger.warning(f"Повтор {attempt + 1}/{max_retries} для карточек товаров через {wait_time}сек: {e}")
                await asyncio.sleep(wait_time)
                continue
            else:
                logger.error(f"Ошибка получения карточек товаров после {attempt + 1} попыток: {e}")
                return {}
    return {}

async def get_advert_data_async_with_retry(date_from, date_to, headers, session, max_retries=3):
    """Асинхронно получает данные о расходах на РК с повторными попытками"""
    for attempt in range(max_retries):
        try:
            advert_data = await get_advert_expenses_async(date_from, date_to, headers, session)
            if advert_data is not None:
                return advert_data
            elif attempt < max_retries - 1:
                wait_time = 60 * (2 ** attempt)
                logger.warning(f"Повтор {attempt + 1}/{max_retries} для расходов на РК через {wait_time}сек")
                await asyncio.sleep(wait_time)
                continue
        except Exception as e:
            if attempt < max_retries - 1 and should_retry_for_error(str(e)):
                wait_time = 60 * (2 ** attempt)
                logger.warning(f"Повтор {attempt + 1}/{max_retries} для расходов на РК через {wait_time}сек: {e}")
                await asyncio.sleep(wait_time)
                continue
            else:
                logger.error(f"Ошибка получения расходов на РК после {attempt + 1} попыток: {e}")
                return []
    return []

async def get_advert_expenses_async(date_from, date_to, headers, session):
    """Асинхронно получает данные о расходов на РК"""
    try:
        params = {
            "from": date_from,
            "to": date_to
        }
        logger.info(f"Запрос данных расходов на РК с dateFrom: {date_from}")
        
        advert_data = await make_async_request(session, url_advert_expenses, headers, params=params, method='GET')
        
        if advert_data and isinstance(advert_data, list):
            logger.info(f"Успешно получены данные о расходах на РК: {len(advert_data)} записей")
            return advert_data
        else:
            logger.warning(f"Не удалось получить данные расходов на РК или пустой ответ: {advert_data}")
            return []
            
    except Exception as e:
        logger.error(f"Ошибка в get_advert_expenses_async: {e}")
        return []
    
async def check_critical_data_missing(orders_data, sales_data, expenses_data, all_campaigns_response, username):
    """
    Проверяет, отсутствуют ли критические данные для обработки
    Возвращает True если данные критически недостаточны для обработки
    """
    # Критически важно иметь либо заказы, либо продажи, либо кампании
    has_orders = orders_data and len(orders_data) > 0
    has_sales = sales_data and len(sales_data) > 0
    has_expenses = expenses_data and len(expenses_data) > 0
    adverts = all_campaigns_response.get('adverts') if isinstance(all_campaigns_response, dict) else []
    if not isinstance(adverts, list):
        adverts = []
    has_campaigns = len(adverts) > 0
    
    # Пустой период сам по себе валиден. Ошибки HTTP проверяются отдельно.
    if not has_orders and not has_sales and not has_expenses and not has_campaigns:
        logger.info(f"За период для {username} нет заказов, продаж, расходов и кампаний")
        return True
    
    # Если есть хоть какие-то данные - продолжаем обработку
    logger.info(f"Данные для {username}: заказы={has_orders}, продажи={has_sales}, кампании={has_campaigns}")
    return False
    
async def get_sales_data_async(date_from, headers, session, max_requests=10):
    """
    Асинхронно получает данные о продажах с пагинацией для больших интервалов
    """
    all_sales_data = []
    last_change_date = date_from
    request_count = 0
    
    try:
        while request_count < max_requests:
            request_count += 1
            
            params = {
                "dateFrom": last_change_date,
                "flag": 0  # Используем пагинацию по lastChangeDate
            }
            
            logger.info(f"Запрос данных о продажах {request_count} с dateFrom: {last_change_date}")
            sales_batch = await make_async_request(session, url_sales, headers, params=params, method='GET')
            
            if not sales_batch or not isinstance(sales_batch, list):
                logger.warning(f"Получен некорректный ответ о продажах: {type(sales_batch)}")
                break
            
            # Если получен пустой массив - все данные выгружены
            if len(sales_batch) == 0:
                logger.info("Получен пустой массив - все продажи выгружены")
                break
            
            logger.info(f"Получено {len(sales_batch)} записей о продажах в батче {request_count}")
            all_sales_data.extend(sales_batch)
            
            # Если получено меньше ~80000 записей, значит это последний батч
            if len(sales_batch) < 80000:
                logger.info(f"Получен последний батч ({len(sales_batch)} записей)")
                break
            
            # Получаем последнюю дату изменения для следующего запроса
            last_record = sales_batch[-1]
            last_change_date = last_record.get('lastChangeDate', '')
            
            if not last_change_date:
                logger.warning("Не удалось получить lastChangeDate из последней записи")
                break
            
            # Преобразуем дату в правильный формат (убираем время если нужно)
            if 'T' in last_change_date:
                last_change_date = last_change_date.split('T')[0]
            
            logger.info(f"Следующий запрос с lastChangeDate: {last_change_date}")
            
            # Небольшая задержка между запросами для соблюдения лимитов
            await asyncio.sleep(60)
        
        logger.info(f"Всего получено {len(all_sales_data)} записей о продажах за {request_count} запросов")
        return all_sales_data
        
    except Exception as e:
        logger.error(f"Ошибка при получении данных о продажах с пагинацией: {e}")
        # Возвращаем пустой список, но логируем ошибку
        return []
    
def calculate_buyouts_from_sales(sales_data):
    """
    Рассчитывает количество и сумму выкупов из данных о продажах
    """
    buyouts_by_date_article = defaultdict(lambda: {'count': 0, 'sum': Decimal('0'), 'missing_price_count': 0})
    
    if not sales_data or not isinstance(sales_data, list):
        logger.warning("Нет данных о продажах для расчета выкупов")
        return {}
    
    for sale in sales_data:
        try:
            if not isinstance(sale, dict):
                continue
                
            # Проверяем, что это реальная продажа (не возврат и т.д.)
            if not sale.get('isRealization', True) or str(sale.get('saleID', '')).startswith('R'):
                continue
                
            # Извлекаем дату из поля date
            sale_date_str = sale.get('date', '')
            if not sale_date_str:
                continue
                
            # Преобразуем дату в формат YYYY-MM-DD
            if 'T' in sale_date_str:
                sale_date = sale_date_str.split('T')[0]
            else:
                sale_date = sale_date_str
            
            nm_id = str(sale.get('nmId', ''))
            if not nm_id:
                continue
            
            bucket = buyouts_by_date_article[(sale_date, nm_id)]
            bucket['count'] += 1
            try:
                price_with_disc = Decimal(str(sale.get('priceWithDisc')))
                if not price_with_disc.is_finite() or price_with_disc < 0:
                    raise ValueError('invalid sale amount')
            except (InvalidOperation, ValueError, TypeError):
                bucket['missing_price_count'] += 1
                bucket['sum'] = None
                logger.warning('Missing or invalid sale price for article %s on %s', nm_id, sale_date)
                continue
            if bucket['sum'] is not None:
                bucket['sum'] += price_with_disc
                
        except (KeyError, ValueError, TypeError) as e:
            logger.warning(f"Ошибка при обработке продажи {sale}: {e}")
            continue
    
    logger.info(f"Рассчитано выкупов для {len(buyouts_by_date_article)} комбинаций дата-артикул")
    return buyouts_by_date_article
    
async def filter_campaigns_by_user_articles(all_campaigns_list, user_articles, headers, session):
    """
    Асинхронно фильтрует кампании по артикулам пользователя
    """
    search_advertIds = []
    rack_advertIds = []
    user_articles_set = set(map(str, user_articles))

    logger.info(f"Количество артикулов пользователя: {len(user_articles_set)}")
    
    for active_campaign in all_campaigns_list:
        if active_campaign.get('status') in (9, 11):  # Только активные и приостановленные кампании
            campaign_type = active_campaign.get('type')
            campaign_advert_ids = []
            
            # Собираем все advertId из кампании
            for advert in active_campaign.get('advert_list', []):
                if 'advertId' in advert:
                    campaign_advert_ids.append(advert['advertId'])
            
            if not campaign_advert_ids:
                continue
                
            # Получаем детали кампании для извлечения артикулов
            campaign_articles = await get_campaign_articles_async(campaign_advert_ids, headers, session, campaign_type)
            
            # Проверяем есть ли пересечение артикулов кампании с артикулами пользователя
            if campaign_articles and user_articles_set.intersection(campaign_articles):
                if campaign_type == 9:  # Поисковые кампании
                    search_advertIds.extend(campaign_advert_ids)
                elif campaign_type == 8:  # Кампании на полке
                    rack_advertIds.extend(campaign_advert_ids)
    
    logger.info(f"Найдено search_advertIds: {len(search_advertIds)}, rack_advertIds: {len(rack_advertIds)}")
    return search_advertIds, rack_advertIds

async def get_campaign_articles_async(advert_ids, headers, session, campaign_type):
    """
    Асинхронно получает артикулы из кампании по advert_ids
    """
    articles = set()
    try:
        if not advert_ids:
            return articles
            
        advert_details = await get_advert_detail_async(advert_ids, headers, session)
        if not advert_details:
            logger.info('Список advert_details пуст')
            return articles
        
        for advert in advert_details:
            if not isinstance(advert, dict):
                continue

            nm_settings = advert.get("nm_settings") or []
            for setting in nm_settings:
                if isinstance(setting, dict) and setting.get("nm_id") is not None:
                    articles.add(str(setting["nm_id"]))

            if campaign_type == 9:  # Поисковые кампании
                if 'unitedParams' in advert and advert['unitedParams']:
                    for param in advert['unitedParams']:
                        if 'nms' in param:
                            articles.update(map(str, param['nms']))
            elif campaign_type == 8:  # Кампании на полке
                if 'autoParams' in advert and advert['autoParams']:
                    auto_params = advert['autoParams']
                    if 'nms' in auto_params:
                        articles.update(map(str, auto_params['nms']))
                        
    except Exception as e:
        logger.warning(f"Ошибка получения артикулов кампании: {e}")
    
    logger.info(f"Извлечено артикулов из кампании: {len(articles)}")
    return articles

async def get_advert_detail_async(advert_ids, headers, session):
    """
    Асинхронно получает детальную информацию о рекламном объявлении
    """
    try:
        response = await make_async_request(
            session,
            url_info_campaign_nmID,
            headers,
            method="GET",
            params={"ids": ",".join(str(advert_id) for advert_id in advert_ids)},
        )
        return normalize_campaign_details(response)
    except Exception as e:
        logger.warning(f"Ошибка получения деталей объявления {advert_ids}: {e}")
    return None

async def get_campaigns_stats_async(search_advertIds, rack_advertIds, date_start, date_end, headers, session):
    """
    Асинхронно получает статистику кампаний - ИСПРАВЛЕННАЯ ВЕРСИЯ
    """
    all_advert_ids = search_advertIds + rack_advertIds
    if not all_advert_ids:
        return []
    
    results = []
    batch_size = 50
    
    for i in range(0, len(all_advert_ids), batch_size):
        batch = all_advert_ids[i:i + batch_size]
        batch_ids = [str(advert_id) for advert_id in batch]
        
        params = {
            "ids": ','.join(batch_ids),
            "beginDate": date_start,
            "endDate": date_end
        }
        
        logger.info(f"Запрос статистики для {len(batch_ids)} кампаний: {batch_ids[:3]}...")
        
        response = await make_async_request(
            session, url_info_campaign_stats, headers, 
            method='GET', params=params
        )
        
        if response and isinstance(response, list):
            results.extend(response)
            logger.info(f"Получено {len(response)} записей статистики")
        else:
            logger.warning(f"Пустой ответ для батча {i//batch_size + 1}")
    
    logger.info(f"Всего получено записей статистики: {len(results)}")
    return results

async def create_and_get_report_async(date_start, date_end, headers, session):
    """
    Асинхронное создание и получение отчета
    """
    try:
        random_uuid = uuid.uuid4()
        uuid_string = str(random_uuid)
        
        params_for_create_report = {
            "id": uuid_string,
            "reportType": "DETAIL_HISTORY_REPORT",
            "userReportName": "Card report",
            "params": {
                "nmIDs": [],
                "startDate": date_start,
                "endDate": date_end,
                "timezone": "Europe/Moscow",
                "aggregationLevel": "day",
                "skipDeletedNm": False
            }
        }
        
        logger.info(f"Создание отчета с параметрами: {date_start} - {date_end}")
        
        # Создание отчета
        create_response = await make_async_request(
            session, url_create_report, headers, params_for_create_report, 'POST'
        )
        
        if not create_response:
            logger.warning("Ошибка создания отчета - пустой ответ")
            return None
        
        # Проверяем успешность создания отчета
        if isinstance(create_response, dict) and create_response.get('error'):
            logger.warning(f"Ошибка API при создании отчета: {create_response.get('error')}")
            return None
        
        logger.info(f"Отчет создан успешно, ID: {uuid_string}")
        
        # Ждем генерацию отчета (увеличиваем время ожидания)
        await asyncio.sleep(10)
        
        # Получение отчета (бинарные данные)
        url_get_report = f'https://seller-analytics-api.wildberries.ru/api/v2/nm-report/downloads/file/{uuid_string}'
        logger.info(f"Запрос отчета по URL: {url_get_report}")
        
        response_content = await make_async_request(
            session, url_get_report, headers, None, 'GET', expect_json=False
        )
        
        if response_content:
            logger.info(f"Получен отчет, размер: {len(response_content)} байт")
            return await process_zip_report_async(response_content, session)
        else:
            logger.warning("Не удалось получить содержимое отчета")
            return None
            
    except Exception as e:
        logger.error(f"Ошибка при работе с отчетом: {e}")
        return None
    
async def make_batched_requests_async(url, advert_ids, headers, session):
    results = []
    for i in range(0, len(advert_ids), 50):
        batch = advert_ids[i:i+50]
        response = await make_async_request(
            session,
            url,
            headers,
            method="GET",
            params={"ids": ",".join(str(advert_id) for advert_id in batch)},
        )
        results.extend(normalize_campaign_details(response))
    return results


def normalize_campaign_details(response):
    """Normalize the current WB campaign response to the historic internal shape."""
    if isinstance(response, dict):
        campaigns = response.get("adverts") or []
    elif isinstance(response, list):
        campaigns = response
    else:
        campaigns = []

    normalized = []
    for campaign in campaigns:
        if not isinstance(campaign, dict):
            continue
        item = dict(campaign)
        advert_id = item.get("advertId") or item.get("id")
        if advert_id is not None:
            item["advertId"] = advert_id
        normalized.append(item)
    return normalized

async def process_zip_report_async(response_content, session):
    """
    Асинхронная обработка ZIP отчета
    """
    try:
        if not response_content:
            return None
            
        # Проверяем, является ли content ZIP файлом
        if len(response_content) >= 4 and response_content[:4] == b'PK\x03\x04':
            logger.info("Обнаружена ZIP сигнатура")
            
            try:
                with zipfile.ZipFile(BytesIO(response_content), 'r') as zip_ref:
                    file_list = zip_ref.namelist()
                    csv_files = [f for f in file_list if f.endswith('.csv')]
                    
                    if not csv_files:
                        return None
                    
                    for csv_file in csv_files:
                        try:
                            with zip_ref.open(csv_file) as f:
                                content = f.read()
                                # Асинхронная обработка CSV
                                loop = asyncio.get_event_loop()
                                df = await loop.run_in_executor(
                                    None, 
                                    lambda: pd.read_csv(BytesIO(content), encoding='utf-8')
                                )
                                
                                if 'dt' in df.columns:
                                    df['dt'] = pd.to_datetime(df['dt'])
                                
                                df = df.where(pd.notnull(df), None)
                                result_json = df.to_dict(orient='records')
                                
                                return result_json
                                
                        except Exception as e:
                            logger.error(f"Ошибка при обработке файла {csv_file}: {e}")
                            continue
                    
            except zipfile.BadZipFile:
                # Пробуем прочитать как CSV напрямую
                return await read_csv_directly_async(response_content)
                
        else:
            return await read_csv_directly_async(response_content)
            
    except Exception as e:
        logger.error(f"Общая ошибка при обработке отчета: {e}")
        return None

async def get_product_cart_list_async(headers, session):
    """
    Асинхронное получение списка карточек товаров
    """
    results = {}

    params = {
        "settings": {
            "cursor": {
                "limit": 100
            },
            "filter": {
                "withPhoto": -1
            }
        }
    }

    try:
        response = await make_async_request(
            session, url_product_cart_list, headers, params, 'POST'
        )
        
        if not response:
            return results
        
        updatedAt = response.get('cursor', {}).get('updatedAt', '')
        nmID = response.get('cursor', {}).get('nmID', 0)
        total = response.get('cursor', {}).get('total', 0)

        # Обрабатываем первую страницу
        for resp in response.get('cards', []):
            nm_id = resp.get('nmID', 0)
            vendor_code = resp.get('vendorCode', '')
            photos = resp.get('photos', [])
            photo_url = photos[0].get('big', '') if photos else ''
            product_name = resp.get('title', '')
            results[nm_id] = [vendor_code, photo_url, product_name]

        # Обрабатываем остальные страницы если нужно
        while total > 99:
            params = {
                "settings": {
                    "cursor": {
                        "limit": 100,
                        "updatedAt": updatedAt,
                        "nmID": nmID
                    },
                    "filter": {
                        "withPhoto": -1
                    }
                }
            }

            response = await make_async_request(
                session, url_product_cart_list, headers, params, 'POST'
            )
            
            if not response:
                break
                
            updatedAt = response.get('cursor', {}).get('updatedAt', '')
            nmID = response.get('cursor', {}).get('nmID', 0)
            total = response.get('cursor', {}).get('total', 0)

            for resp in response.get('cards', []):
                nm_id = resp.get('nmID', 0)
                vendor_code = resp.get('vendorCode', '')
                photos = resp.get('photos', [])
                photo_url = photos[0].get('big', '') if photos else ''
                product_name = resp.get('title', '')
                results[nm_id] = [vendor_code, photo_url, product_name]

        return results

    except Exception as e:
        logger.error(f"Ошибка при получении карточек товаров: {e}")
        return {}

async def read_csv_directly_async(content):
    """
    Асинхронное прямое чтение CSV
    """
    try:
        loop = asyncio.get_event_loop()
        df = await loop.run_in_executor(
            None,
            lambda: pd.read_csv(BytesIO(content), encoding='utf-8')
        )
        
        if 'dt' in df.columns:
            df['dt'] = pd.to_datetime(df['dt'])
        
        df = df.where(pd.notnull(df), None)
        return df.to_dict(orient='records')
        
    except Exception as e:
        logger.error(f"Ошибка при прямом чтении CSV: {e}")
        return None
    
async def get_orders_data_async(date_from, headers, session):
    """Асинхронно получает данные о заказах"""
    try:
        params = {"dateFrom": date_from}
        logger.info(f"Запрос данных заказов с dateFrom: {date_from}")
        
        orders_data = await make_async_request(session, url_orders, headers, params=params, method='GET')
        
        if orders_data and isinstance(orders_data, list):
            logger.info(f"Успешно получены данные о заказах: {len(orders_data)} записей")
            return orders_data
        else:
            logger.warning(f"Не удалось получить данные заказов или пустой ответ: {orders_data}")
            return []
            
    except Exception as e:
        logger.error(f"Ошибка в get_orders_data_async: {e}")
        return []

def process_advert_expenses(expenses_data):
    """
    Суммирует расходы по одинаковым advertId.
    """
    advert_expenses = defaultdict(int)
    
    for entry in expenses_data:
        advert_id = entry['advertId']
        data = entry['updTime'].split('T')[0]
        advert_expenses[(advert_id, data)] += entry['updSum']
    
    return advert_expenses

def calculate_avg_spp(orders_data):
    """Рассчитывает среднее значение SPP по датам и артикулам - ИСПРАВЛЕННАЯ ВЕРСИЯ"""
    logger.info(f"Расчет SPP: получено {len(orders_data) if orders_data else 0} заказов")
    
    if not orders_data or not isinstance(orders_data, list):
        logger.warning("Нет данных заказов для расчета SPP")
        return {}
    
    # Логируем пример заказа для отладки
    if orders_data and len(orders_data) > 0:
        sample_order = orders_data[0]
        logger.info(f"Пример заказа для SPP: nmId={sample_order.get('nmId')}, date={sample_order.get('date')}, spp={sample_order.get('spp')}")
    
    spp_by_date_article = defaultdict(list)
    
    for order in orders_data:
        try:
            if not isinstance(order, dict):
                continue
                
            # Извлекаем дату из поля date
            order_date_str = order.get('date', '')
            if not order_date_str:
                continue
                
            # Преобразуем дату в формат YYYY-MM-DD
            if 'T' in order_date_str:
                order_date = order_date_str.split('T')[0]
            else:
                order_date = order_date_str
            
            nm_id = str(order.get('nmId', ''))
            if not nm_id:
                continue
                
            # Получаем SPP (может быть 0)
            spp = float(order.get('spp', 0))
            
            # Учитываем ВСЕ заказы, включая с SPP = 0
            spp_by_date_article[(order_date, nm_id)].append(spp)
                
        except (KeyError, ValueError, TypeError) as e:
            logger.warning(f"Ошибка при обработке заказа для SPP: {e}")
            continue
    
    # Рассчитываем среднее SPP для каждой комбинации дата-артикул
    avg_spp_results = {}
    for (date_str, article), spp_values in spp_by_date_article.items():
        if spp_values:
            avg_spp = sum(spp_values) / len(spp_values)
            avg_spp_results[(date_str, str(article))] = round(avg_spp, 2)
        else:
            avg_spp_results[(date_str, str(article))] = 0
    
    logger.info(f"Рассчитано средних SPP для {len(avg_spp_results)} комбинаций дата-артикул")
    
    # Логируем несколько примеров для отладки
    if avg_spp_results:
        sample_items = list(avg_spp_results.items())[:3]
        logger.info(f"Примеры рассчитанных SPP: {sample_items}")
    
    return avg_spp_results

async def save_user_stats_to_db_async(campaign_stats, search_campaign, rack_campaign, report_data, 
                                     avg_spp_by_date_article, product_cart_list, token_name, user_id, token_id,
                                    date_start_str, date_end_str, buyouts_by_date_article, advert_expenses):
    """
    Асинхронно сохраняет статистику пользователя в базу данных
    """
    try:
        logger.info(f"Начало сохранения данных для пользователя {user_id}")
        
        # 1. Создаем асинхронную обертку для сохранения в БД
        @sync_to_async
        def save_to_db(objects_to_create):
            """
            Синхронная функция для массового сохранения объектов в БД
            """
            try:
                with transaction.atomic():
                    if objects_to_create:
                        created_count = Statics.objects.bulk_create(
                            objects_to_create,
                            update_conflicts=True,
                            update_fields=[
                                'adv_expenses', 'clicks_PK', 'views_PK', 'total_num_orders', 'total_sum_orders', 
                                'total_basket', 'basket_PK', 'orders_num_PK', 'orders_sum_PK', 'avg_spp',
                                'views_AYK', 'clicks_AYK', 'basket_AYK', 'orders_AYK', 'cost_AYK',
                                'views_APK', 'clicks_APK', 'basket_APK', 'orders_APK', 'cost_APK',
                                'buyouts_num', 'buyouts_sum', 'buyouts_missing_price_count', 'openCardCount', 'addToCartCount',
                                'img_url', 'article_number_seller', 'token_name', 'product_name'
                            ],
                            unique_fields=['user_id', 'token_id', 'date', 'article_number_WB']
                        )
                        logger.info(f"Успешно сохранено {len(created_count)} записей")
                        return len(created_count)
                    return 0
            except Exception as e:
                logger.error(f"Ошибка при сохранении в БД: {e}")
                return 0
        
        # 2. Синхронная функция для подготовки данных
        def prepare_data_sync():
            objects_to_create = []
            
            # Создаем диапазон дат
            start_date = datetime.datetime.strptime(date_start_str, '%Y-%m-%d').date()
            end_date = datetime.datetime.strptime(date_end_str, '%Y-%m-%d').date()
            
            current_date = start_date
            date_range = []
            while current_date <= end_date:
                date_range.append(current_date)
                current_date += datetime.timedelta(days=1)
            
            logger.info(f"Обрабатываем диапазон из {len(date_range)} дней")
            
            # Преобразуем списки кампаний в словари для быстрого поиска
            search_campaign_dict = convert_campaigns_to_dict(search_campaign)
            rack_campaign_dict = convert_campaigns_to_dict(rack_campaign)
            
            logger.info(f"Размер search_campaign_dict: {len(search_campaign_dict)}")
            logger.info(f"Размер rack_campaign_dict: {len(rack_campaign_dict)}")
            
            # Получаем все уникальные артикулы из всех источников
            all_articles = set()
            
            # Из campaign_stats
            if campaign_stats:
                campaign_articles = set()
                for campaign_stat in campaign_stats:
                    for day in campaign_stat.get('days', []):
                        for app in day.get('apps', []):
                            for nm in app.get('nms', []):
                                nm_id = str(nm.get('nmId', ''))
                                if nm_id and nm_id != 'nan':
                                    campaign_articles.add(nm_id)
                all_articles.update(campaign_articles)
                logger.info(f"Артикулы из campaign_stats: {len(campaign_articles)}")
            
            logger.info(f"Всего уникальных артикулов для обработки: {len(all_articles)}")
            
            if report_data and isinstance(report_data, list):
                for report_item in report_data:
                    if isinstance(report_item, dict):
                        nm_id = str(report_item.get('nmID') or report_item.get('nmId') or '').strip()
                        if nm_id and nm_id != 'nan':
                            all_articles.add(nm_id)

            for key in list(avg_spp_by_date_article.keys()) + list(buyouts_by_date_article.keys()):
                if isinstance(key, (list, tuple)) and len(key) >= 2:
                    nm_id = str(key[1] or '').strip()
                    if nm_id and nm_id != 'nan':
                        all_articles.add(nm_id)

            if product_cart_list and isinstance(product_cart_list, dict):
                for nm_id in product_cart_list.keys():
                    nm_id = str(nm_id or '').strip()
                    if nm_id and nm_id != 'nan':
                        all_articles.add(nm_id)

            if not all_articles:
                logger.warning("Нет артикулов для обработки")
                return []
            
            # Подготавливаем данные для каждой комбинации дата-артикул
            for date_obj in date_range:
                date_str = date_obj.strftime('%Y-%m-%d')
                logger.info(f"Обрабатываем дату: {date_str}")
                
                articles_with_data = 0
                articles_without_data = 0
                
                for article_number in all_articles:
                    try:
                        # Получаем статистику для конкретной даты и артикула
                        article_stats = get_article_stats_for_date(
                            campaign_stats, search_campaign_dict, rack_campaign_dict,
                            report_data, article_number, date_str, advert_expenses
                        )
                        
                        # Если нет данных, пропускаем этот артикул для данной даты
                        if article_stats is None:
                            articles_without_data += 1
                            continue
                        else:
                            articles_with_data += 1
                        
                        # Добавляем SPP
                        avg_spp = avg_spp_by_date_article.get((date_str, str(article_number)), 0)
                        article_stats['avg_spp'] = float(avg_spp)
                        
                        # Получаем данные из product_cart_list
                        try:
                            product_data = product_cart_list.get(int(article_number), ['', '', ''])
                        except (ValueError, TypeError):
                            product_data = ['', '', '']
                        
                        article_number_seller = product_data[0] if len(product_data) > 0 else ''
                        img_url = product_data[1] if len(product_data) > 1 else ''
                        product_name = product_data[2] if len(product_data) > 2 else ''

                        buyouts_data = buyouts_by_date_article.get((date_str, str(article_number)), {'count': 0, 'sum': 0.0})
                        buyouts_num = buyouts_data['count']
                        buyouts_sum = buyouts_data['sum']
                        
                        # Создаем объект Statics
                        obj = Statics(
                            user_id=user_id,
                            token_id=token_id,
                            token_name=token_name,
                            img_url=img_url,
                            date=date_obj,
                            article_number_WB=str(article_number),
                            article_number_seller=article_number_seller,
                            product_name=product_name,
                            
                            # Общие показатели
                            total_views=None,
                            total_clicks=article_stats.get('openCardCount', 0),
                            total_basket=article_stats.get('total_basket', 0),
                            total_num_orders=article_stats.get('total_num_orders', 0),
                            total_sum_orders=article_stats.get('total_sum_orders', 0),
                            
                            # Рекламные показатели
                            adv_expenses=article_stats.get('adv_expenses', 0),
                            views_PK=article_stats.get('views_PK', 0),
                            clicks_PK=article_stats.get('clicks_PK', 0),
                            basket_PK=article_stats.get('basket_PK', 0),
                            orders_num_PK=article_stats.get('orders_num_PK', 0),
                            orders_sum_PK=article_stats.get('orders_sum_PK', 0),
                            
                            # Поисковые кампании
                            views_AYK=article_stats.get('views_AYK', 0),
                            clicks_AYK=article_stats.get('clicks_AYK', 0),
                            basket_AYK=article_stats.get('basket_AYK', 0),
                            orders_AYK=article_stats.get('orders_AYK', 0),
                            cost_AYK=article_stats.get('cost_AYK', 0),
                            
                            # Кампании на полке
                            views_APK=article_stats.get('views_APK', 0),
                            clicks_APK=article_stats.get('clicks_APK', 0),
                            basket_APK=article_stats.get('basket_APK', 0),
                            orders_APK=article_stats.get('orders_APK', 0),
                            cost_APK=article_stats.get('cost_APK', 0),
                            
                            # Дополнительные метрики
                            avg_spp=article_stats.get('avg_spp', 0),
                            buyouts_num=buyouts_num,
                            buyouts_sum=buyouts_sum,
                            buyouts_missing_price_count=buyouts_data.get('missing_price_count', 0),
                            openCardCount=article_stats.get('openCardCount', 0),
                            addToCartCount=article_stats.get('addToCartCount', 0),
                        )
                        
                        objects_to_create.append(obj)
                        
                    except Exception as e:
                        logger.error(f"Ошибка подготовки данных для {article_number} на {date_str}: {e}")
                        continue
                
                logger.info(f"Дата {date_str}: артикулов с данными={articles_with_data}, без данных={articles_without_data}")
            
            logger.info(f"Подготовлено {len(objects_to_create)} объектов для сохранения")
            return objects_to_create
        
        # Асинхронно выполняем подготовку и сохранение
        objects_to_create = await sync_to_async(prepare_data_sync)()
        
        if objects_to_create:
            saved_count = await save_to_db(objects_to_create)
            success = saved_count > 0
            logger.info(f"Сохранение данных завершено: {success}")
            return success
        else:
            logger.warning("Нет данных для сохранения")
            return False
        
    except Exception as e:
        logger.error(f"Критическая ошибка сохранения: {e}")
        import traceback
        logger.error(traceback.format_exc())
        return False
    
def get_article_stats_for_date(campaign_stats, search_campaign_dict, rack_campaign_dict, report_data, article_number, date_str, advert_expenses):
    """
    Извлекает статистику для конкретного артикула и даты
    """
    # Инициализируем статистику нулевыми значениями
    stats = {
        # Общие показатели (из отчета) - данные по конкретному товару
        'openCardCount': 0,
        'addToCartCount': 0,
        'ordersCount': 0,
        'ordersSumRub': 0,
        
        # Рекламные показатели (только из кампаний) - для конкретного артикула
        'views_total': 0,
        'clicks_total': 0,
        'atbs_total': 0,
        'orders_total': 0,
        'sum_total': 0,
        
        # Поисковые кампании
        'views_AYK': 0,
        'clicks_AYK': 0,
        'basket_AYK': 0,
        'orders_AYK': 0,
        'cost_AYK': 0,
        
        # Кампании на полке
        'views_APK': 0,
        'clicks_APK': 0,
        'basket_APK': 0,
        'orders_APK': 0,
        'cost_APK': 0,
        
        # Расходы
        'adv_expenses': 0,
    }
    
    has_data = False
    
    # Обрабатываем данные отчета
    if report_data and isinstance(report_data, list):
        for report_item in report_data:
            try:
                report_date = report_item.get('dt')
                if isinstance(report_date, str):
                    if 'T' in report_date:
                        report_date = report_date.split('T')[0]
                    report_date = datetime.datetime.strptime(report_date, '%Y-%m-%d').strftime('%Y-%m-%d')
                elif hasattr(report_date, 'strftime'):
                    report_date = report_date.strftime('%Y-%m-%d')
                else:
                    continue
                
                report_article = str(report_item.get('nmID', ''))
                if report_date == date_str and report_article == str(article_number):
                    stats['openCardCount'] += int(report_item.get('openCardCount', 0))
                    stats['addToCartCount'] += int(report_item.get('addToCartCount', 0))
                    stats['ordersCount'] += int(report_item.get('ordersCount', 0))
                    stats['ordersSumRub'] += float(report_item.get('ordersSumRub', 0))
                    has_data = True
            except (ValueError, TypeError) as e:
                logger.warning(f"Ошибка обработки отчета для {article_number}: {e}")
                continue
    
    # Обрабатываем данные кампаний
    if campaign_stats and isinstance(campaign_stats, list):
        for campaign_stat in campaign_stats:
            if not isinstance(campaign_stat, dict):
                continue

            advert_id = campaign_stat.get('advertId')
            if not advert_id:
                continue

            # Определяем тип кампании
            if advert_id in search_campaign_dict:
                campaign_type = 'search'
            elif advert_id in rack_campaign_dict:
                campaign_type = 'rack'
            else:
                continue

            days = campaign_stat.get('days', [])
            for day in days:
                if not isinstance(day, dict):
                    continue

                campaign_date = day.get('date', '')
                if 'T' in campaign_date:
                    campaign_date = campaign_date.split('T')[0]

                if campaign_date != date_str:
                    continue

                # Общий расход кампании за день
                full_expense = float(advert_expenses.get((advert_id, campaign_date), 0) or 0)

                apps = day.get('apps', [])
                if not isinstance(apps, list):
                    continue

                # 1) Считаем общее количество показов по всем товарам в кампании за этот день
                total_views_in_campaign_day = 0
                nms_with_activity = []

                for app in apps:
                    if not isinstance(app, dict):
                        continue
                    for nm in app.get('nms', []):
                        if not isinstance(nm, dict):
                            continue
                        views_nm = int(nm.get('views', 0))
                        if views_nm > 0:
                            total_views_in_campaign_day += views_nm
                            nms_with_activity.append(nm)

                # 2) Второй проход – считаем метрики и распределяем расход для нашего артикула
                for app in apps:
                    if not isinstance(app, dict):
                        continue

                    for nm in app.get('nms', []):
                        if not isinstance(nm, dict):
                            continue

                        nm_id = str(nm.get('nmId', ''))
                        if nm_id != str(article_number):
                            continue

                        views = int(nm.get('views', 0))
                        clicks = int(nm.get('clicks', 0))
                        atbs = int(nm.get('atbs', 0))
                        orders = int(nm.get('orders', 0))
                        sum_val = float(nm.get('sum', 0))
                        sum_total = float(nm.get('sum_price', 0))

                        # Распределяем расход кампании на этот товар
                        allocated_expense = 0.0
                        if full_expense > 0:
                            if total_views_in_campaign_day > 0 and views > 0:
                                allocated_expense = full_expense * (
                                    views / total_views_in_campaign_day
                                )
                            elif nms_with_activity:
                                # если показов нет, делим поровну между всеми нм с активностью
                                allocated_expense = full_expense / len(nms_with_activity)

                        stats['adv_expenses'] += allocated_expense

                        if campaign_type == 'search':
                            stats['views_AYK'] += views
                            stats['clicks_AYK'] += clicks
                            stats['basket_AYK'] += atbs
                            stats['orders_AYK'] += orders
                            stats['cost_AYK'] += sum_val
                        else:  # rack
                            stats['views_APK'] += views
                            stats['clicks_APK'] += clicks
                            stats['basket_APK'] += atbs
                            stats['orders_APK'] += orders
                            stats['cost_APK'] += sum_val

                        stats['views_total'] += views
                        stats['clicks_total'] += clicks
                        stats['atbs_total'] += atbs
                        stats['orders_total'] += orders
                        stats['sum_total'] += sum_total
                        has_data = True
    
    # Если нет данных ни из отчета, ни из кампаний, возвращаем None
    if not has_data:
        return None
    
    # Рассчитываем итоговые показатели
    stats['total_views'] = None  # The funnel supplies openings, not impressions.
    stats['total_clicks'] = stats['openCardCount']
    stats['total_basket'] = stats['addToCartCount']
    stats['total_num_orders'] = stats['ordersCount']
    stats['total_sum_orders'] = stats['ordersSumRub']
    
    # Показатели по PK (общие рекламные)
    stats['views_PK'] = stats['views_total']
    stats['clicks_PK'] = stats['clicks_total']
    stats['basket_PK'] = stats['atbs_total']
    stats['orders_num_PK'] = stats['orders_total']
    stats['orders_sum_PK'] = stats['sum_total']
    
    return stats

def convert_campaigns_to_dict(campaigns_list):
    """
    Преобразует список кампаний в словарь для быстрого поиска
    """
    campaign_dict = {}
    if campaigns_list:
        for campaign in campaigns_list:
            if isinstance(campaign, dict) and 'advertId' in campaign:
                campaign_dict[campaign['advertId']] = campaign
    return campaign_dict

def _split_batches(seq, size):
    for i in range(0, len(seq), size):
        yield seq[i:i+size]

async def fetch_history_async(session, headers, nm_ids, start_date, end_date, aggregation='day'):
    """
    Асинхронно получает историю продаж с правильной обработкой формата ответа
    """
    try:
        data = {
            "selectedPeriod": {"start": start_date, "end": end_date},
            "nmIds": nm_ids,
            "skipDeletedNm": True,
            "aggregationLevel": aggregation
        }
        
        logger.info(f"Запрос истории продаж для {len(nm_ids)} артикулов: {nm_ids[:5]}...")
        
        response = await make_async_request(
            session, url_products_history, headers, data=data, method='POST', expect_json=True
        )
        
        # Проверяем структуру ответа согласно документации
        if isinstance(response, list):
            logger.info(f"Получен валидный ответ: {len(response)} элементов")
            return response
        elif isinstance(response, dict):
            # Обрабатываем возможные ошибки API
            if response.get('error'):
                error_msg = response.get('error')
                logger.warning(f"API error in fetch_history_async: {error_msg}")
                return []
            # Проверяем альтернативные форматы данных
            if 'data' in response and isinstance(response['data'], list):
                return response['data']
        elif isinstance(response, str):
            logger.warning(f"API вернул строку: {response[:200]}")
            return []
        
        logger.warning(f"Неожиданный формат ответа: {type(response)}")
        return []
        
    except Exception as e:
        logger.error(f"Ошибка в fetch_history_async: {e}")
        return []

def _history_to_report_like(product_block):
    """
    Преобразует блок истории в формат отчета согласно документации WB API
    """
    out = []
    
    try:
        if not isinstance(product_block, dict):
            logger.warning("product_block не является словарем")
            return out
            
        # Извлекаем данные продукта согласно документации
        product_data = product_block.get('product', {})
        if not product_data:
            logger.warning("Отсутствует поле 'product' в ответе")
            return out
            
        # Получаем nmId из product блока
        nm_id = product_data.get('nmId')
        if not nm_id:
            logger.warning("Отсутствует nmId в product блоке")
            return out
            
        # Получаем историю продаж
        history = product_block.get('history', [])
        if not history:
            logger.info(f"Нет истории для nmId {nm_id}")
            return out
            
        if not isinstance(history, list):
            logger.warning(f"History не является списком для nmId {nm_id}")
            return out
        
        # Преобразуем каждую запись истории в формат отчета
        for history_item in history:
            if not isinstance(history_item, dict):
                continue
                
            try:
                report_item = {
                    'dt': history_item.get('date', ''),
                    'nmID': nm_id,
                    'openCardCount': int(history_item.get('openCount', 0)),
                    'addToCartCount': int(history_item.get('cartCount', 0)),
                    'ordersCount': int(history_item.get('orderCount', 0)),
                    'ordersSumRub': float(history_item.get('orderSum', 0))
                }
                
                # Проверяем, что есть хотя бы какие-то данные
                has_data = any([
                    report_item['openCardCount'] > 0,
                    report_item['addToCartCount'] > 0,
                    report_item['ordersCount'] > 0,
                    report_item['ordersSumRub'] > 0
                ])
                
                if has_data:
                    out.append(report_item)
                    
            except (ValueError, TypeError) as e:
                logger.warning(f"Ошибка преобразования данных истории для nmId {nm_id}: {e}")
                continue
                
        logger.info(f"Преобразовано {len(out)} записей для nmId {nm_id}")
                
    except Exception as e:
        logger.error(f"Критическая ошибка в _history_to_report_like: {e}")
    
    return out

async def get_sales_funnel_alternative_async(user_articles, date_start, date_end, headers, session):
    """
    Альтернативный метод получения данных воронки продаж с правильной обработкой формата WB API
    """
    all_report_data = []
    
    try:
        if not user_articles:
            logger.warning("Нет артикулов для альтернативного метода")
            return all_report_data
            
        # Преобразуем артикулы в целые числа (nmIds)
        nm_ids = []
        for article in user_articles:
            try:
                nm_id = int(article)
                nm_ids.append(nm_id)
            except (ValueError, TypeError):
                logger.warning(f"Некорректный артикул: {article}")
                continue
            
        if not nm_ids:
            logger.warning("Нет валидных nm_ids для запроса")
            return all_report_data
            
        logger.info(f"Альтернативный метод: запрос для {len(nm_ids)} артикулов за период {date_start} - {date_end}")
        
        # Разбиваем артикулы на батчи по 20 (ограничение API)
        batches = list(_split_batches(nm_ids, 20))
        logger.info(f"Создано {len(batches)} батчей для обработки")
        
        for i, batch in enumerate(batches, 1):
            logger.info(f"Обработка батча {i}/{len(batches)}: {len(batch)} артикулов")
            
            resp = await fetch_history_async(session, headers, batch, date_start, date_end, aggregation='day')
            
            if not resp:
                logger.warning(f"Пустой ответ для батча {i}")
                continue
                
            if not isinstance(resp, list):
                logger.warning(f"Некорректный тип ответа для батча {i}: {type(resp)}")
                continue
                
            batch_report_count = 0
            processed_products = 0
            
            for product_block in resp:
                if not isinstance(product_block, dict):
                    continue
                    
                report_items = _history_to_report_like(product_block)
                all_report_data.extend(report_items)
                batch_report_count += len(report_items)
                processed_products += 1
            
            logger.info(f"Батч {i}: обработано {processed_products} продуктов, {batch_report_count} записей")
            
            # Задержка для соблюдения лимитов API (только если есть еще батчи)
            if i < len(batches):
                wait_time = 21  # 21 секунда между запросами
                logger.info(f"Задержка {wait_time} сек перед следующим батчем")
                await asyncio.sleep(wait_time)
        
        logger.info(f"Альтернативный метод завершен: всего получено {len(all_report_data)} записей воронки продаж")
        
        # Логируем пример данных для отладки
        if all_report_data:
            sample = all_report_data[:2]
            logger.info(f"Пример данных: {sample}")
        
        return all_report_data
        
    except Exception as e:
        logger.error(f"Критическая ошибка в альтернативном методе воронки продаж: {e}")
        import traceback
        logger.error(traceback.format_exc())
        return []

@shared_task
def deleter_statics():
    from accounts.plans import PLAN_DEFINITIONS
    # Retain the longest sold history, also after expiry or plan changes.
    retention_days = max(plan['limits']['history_days'] for plan in PLAN_DEFINITIONS.values())
    cutoff_date = timezone.localdate() - datetime.timedelta(days=retention_days)
    Statics.objects.filter(date__lt=cutoff_date).delete()
