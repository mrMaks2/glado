from celery import shared_task
from .models import Statics
from api_tokens.models import UserWBToken
import datetime
import logging
import uuid
from collections import defaultdict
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
from contextlib import contextmanager
import functools

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('statistics_app.tasks')

url_all_campaigns = 'https://advert-api.wildberries.ru/adv/v1/promotion/count' # GET
url_info_campaign_nmID = 'https://advert-api.wildberries.ru/adv/v1/promotion/adverts' # POST
url_info_campaign_stats = 'https://advert-api.wildberries.ru/adv/v3/fullstats' # GET
url_create_report = 'https://seller-analytics-api.wildberries.ru/api/v2/nm-report/downloads' # POST
url_orders = 'https://statistics-api.wildberries.ru/api/v1/supplier/orders' # GET
url_sales = 'https://statistics-api.wildberries.ru/api/v1/supplier/sales' # GET
url_product_cart_list = 'https://content-api.wildberries.ru/content/v2/get/cards/list' # POST

# Контекстный менеджер для блокировок задач
@contextmanager
def task_lock(lock_key, timeout=3600):
    """Улучшенный контекстный менеджер для блокировок"""
    lock_acquired = cache.add(lock_key, 'true', timeout)
    try:
        yield lock_acquired
    finally:
        if lock_acquired:
            cache.delete(lock_key)

def get_task_lock_key(task_name, *args):
    """
    Генерирует ключ блокировки для задачи
    """
    args_str = '_'.join(str(arg) for arg in args if arg)
    return f'task_lock_{task_name}_{args_str}'

async def make_async_request(session, url, headers, data=None, method='GET', expect_json=True, params=None, max_retries=3):
    """
    Улучшенная версия с повторными попытками для временных ошибок
    """
    for attempt in range(max_retries):
        try:
            if method.upper() == 'POST':
                async with session.post(url, headers=headers, json=data, timeout=aiohttp.ClientTimeout(total=30)) as response:
                    if expect_json:
                        result = await response.json()
                    else:
                        result = await response.read()
            else:
                async with session.get(url, headers=headers, params=params, timeout=aiohttp.ClientTimeout(total=30)) as response:
                    if expect_json:
                        result = await response.json()
                    else:
                        result = await response.read()
            
            # Проверяем на наличие ошибок в ответе
            if isinstance(result, dict) and result.get('error'):
                error_msg = str(result.get('error')).lower()
                if should_retry_for_error(error_msg):
                    if attempt < max_retries - 1:
                        wait_time = 2 ** attempt  # Экспоненциальная задержка
                        logger.warning(f"Повтор {attempt + 1}/{max_retries} для {url} из-за ошибки API: {result.get('error')}")
                        await asyncio.sleep(wait_time)
                        continue
                    else:
                        logger.error(f"API error после {max_retries} попыток для {url}: {result.get('error')}")
                        return None
                else:
                    # Критическая ошибка, не повторяем
                    logger.error(f"Критическая ошибка API для {url}: {result.get('error')}")
                    return None
            
            return result
            
        except (aiohttp.ClientError, asyncio.TimeoutError, ConnectionError) as e:
            if attempt < max_retries - 1 and should_retry_for_error(str(e)):
                wait_time = 2 ** attempt  # Экспоненциальная задержка
                logger.warning(f"Повтор {attempt + 1}/{max_retries} для {url} через {wait_time}сек: {e}")
                await asyncio.sleep(wait_time)
                continue
            else:
                logger.error(f"Async request error to {url} после {attempt + 1} попыток: {e}")
                return None
        except Exception as e:
            logger.error(f"Неожиданная ошибка в make_async_request для {url}: {e}")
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
    Улучшенная версия обработки пользователей батчами с безопасным asyncio
    """
    lock_key = get_task_lock_key('process_users_in_batches', interval)
    
    with task_lock(lock_key, 3600) as acquired:
        if not acquired:
            logger.warning("Обработка батчей уже запущена, пропускаем")
            return "Already running"

        try:
            # Получаем активные токены
            active_token_ids = list(UserWBToken.objects.filter(
                is_active=True
            ).values_list('id', flat=True))
            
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
                        # Проверяем блокировку
                        token_lock_key = get_task_lock_key('process_single_user_token', token_id, interval)
                        if not cache.add(token_lock_key, 'true', 3600):
                            logger.warning(f"Токен {token_id} уже обрабатывается, пропускаем")
                            continue
                            
                        # Используем apply_async с улучшенными настройками
                        result = process_single_user_token.apply_async(
                            args=[token_id, interval],
                            countdown=min(60, batch_num * 5),
                            retry=True,
                            retry_policy={
                                'max_retries': 3,
                                'interval_start': 60,
                                'interval_step': 60,
                                'interval_max': 300,
                            },
                            # Ограничиваем время выполнения задачи
                            time_limit=1800,  # 30 минут
                            soft_time_limit=1500  # 25 минут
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
                    
                    if should_retry_for_error(str(e)) and batch_num <= total_batches:
                        logger.warning(f"Повторная попытка для батча {batch_num} из-за временной ошибки")
                        retry_batch_task.apply_async(
                            args=[batch, interval, batch_num],
                            countdown=300
                        )
                
                # Задержка между батчами
                if i + batch_size < total_tokens:
                    delay = min(30, 3 * batch_num)
                    time.sleep(delay)
            
            # Финальный статус
            final_status = {
                'is_running': False,
                'completed_at': timezone.now().isoformat(),
                'successful_batches': successful_batches,
                'failed_batches': failed_batches,
                'success_rate': (successful_batches / total_batches * 100) if total_batches > 0 else 0
            }
            update_batch_processing_status(final_status)
            
            logger.info(f"Обработка завершена: {successful_batches}/{total_batches} батчей успешно")
            return f"Processed {successful_batches}/{total_batches} batches"
            
        except Exception as e:
            logger.error(f"Критическая ошибка в process_users_in_batches: {e}")
            
            update_batch_processing_status({
                'is_running': False,
                'error': str(e),
                'failed_at': timezone.now().isoformat()
            })
            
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
    lock_key = get_task_lock_key('retry_batch_task', tuple(batch_token_ids), interval, batch_num)
    
    with task_lock(lock_key, 1800) as acquired:
        if not acquired:
            logger.warning(f"Повторная обработка батча {batch_num} уже выполняется")
            return f"Retry batch {batch_num} already running"

        try:
            logger.info(f"Повторная обработка батча {batch_num} с {len(batch_token_ids)} токенами")
            
            processed_count = 0
            for token_id in batch_token_ids:
                try:
                    # Проверяем блокировку для каждого токена
                    token_lock_key = get_task_lock_key('process_single_user_token', token_id, interval)
                    if not cache.add(token_lock_key, 'true', 3600):
                        logger.warning(f"Токен {token_id} уже обрабатывается, пропускаем")
                        continue
                        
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
                    processed_count += 1
                except Exception as e:
                    logger.error(f"Ошибка при повторной постановке задачи для токена {token_id}: {e}")
                    continue
            
            return f"Retry batch {batch_num} scheduled for {processed_count} tokens"
            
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
            (metrics['processed_tokens'] / metrics['total_tokens']) * 100, 2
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

@shared_task(bind=True, max_retries=3)
def process_all_users_advertising_stats(self, interval=1, token_id=None):
    """
    Основная задача для обработки статистики рекламы всех пользователей с повторными попытками
    """
    lock_key = get_task_lock_key('process_all_users_advertising_stats', interval, token_id)
    
    with task_lock(lock_key, 3600) as acquired:
        if not acquired:
            logger.warning("Задача process_all_users_advertising_stats уже выполняется")
            return "Already running"

        try:
            # Получаем всех активных пользователей с активными токенами
            if token_id:
                try:
                    token = UserWBToken.objects.get(id=token_id, is_active=True)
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
            skipped_tasks = 0
            
            for token in active_tokens:
                try:
                    # Проверяем блокировку для каждого токена
                    token_lock_key = get_task_lock_key('process_single_user_token', token.id, interval)
                    if not cache.add(token_lock_key, 'true', 3600):
                        logger.warning(f"Токен {token.id} уже обрабатывается, пропускаем")
                        skipped_tasks += 1
                        continue
                    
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
                    
                    # Освобождаем блокировку при ошибке
                    cache.delete(get_task_lock_key('process_single_user_token', token.id, interval))
                    
                    # Повторная попытка поставить задачу для токена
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
            
            result = f"Successfully scheduled {successful_tasks} tasks, failed {failed_tasks}, skipped {skipped_tasks}"
            logger.info(result)
            return result
        
        except Exception as e:
            logger.error(f"Ошибка в process_all_users_advertising_stats: {e}")
            
            # Повторная попытка для всей задачи
            if self.request.retries < self.max_retries and should_retry_for_error(str(e)):
                logger.warning(f"Повторная попытка process_all_users_advertising_stats ({self.request.retries + 1}/{self.max_retries})")
                raise self.retry(exc=e, countdown=300)
            else:
                logger.error(f"Превышено количество попыток для process_all_users_advertising_stats")
                return f"Failed after {self.max_retries} retries: {e}"

@shared_task(bind=True, max_retries=5, default_retry_delay=3600)
def process_single_user_token(self, token_id, interval):
    """
    Обрабатывает статистику для одного токена пользователя с безопасным asyncio
    """
    lock_key = get_task_lock_key('process_single_user_token', token_id, interval)
    
    with task_lock(lock_key, 3600) as acquired:
        if not acquired:
            logger.warning(f"Токен {token_id} уже обрабатывается, пропускаем")
            return f"Token {token_id} already being processed"

        try:
            # Получаем токен синхронно
            token = UserWBToken.objects.get(id=token_id, is_active=True)
            user = token.user
            wb_api_token = token.wb_api_token
            
            logger.info(f"Обработка токена {token.token_name} для пользователя {user.username}")
            
            if not token.token_name:
                logger.warning(f"У пользователя {user.username} нет имени токена")
                return f"No token name for user {user.username}"
            
            user_articles = token.articul_numbers
            if not user_articles:
                logger.warning(f"У пользователя {user.username} нет артикулов для токена {token.token_name}")
                return f"No articles for user {user.username}"
            
            # Запускаем асинхронную обработку через безопасный wrapper
            try:
                # Используем декоратор для безопасного запуска asyncio
                success = async_to_sync_celery(process_user_advertising_data_async)(
                    user, wb_api_token, user_articles, token_id, token.token_name, interval
                )
                
                if success:
                    logger.info(f"Успешно обработана статистика для пользователя {user.username}")
                    return f"Success for user {user.username}"
                else:
                    logger.error(f"Ошибка при обработке статистики для пользователя {user.username}")
                    raise Exception(f"Ошибка обработки данных для пользователя {user.username}")
                    
            except Exception as e:
                logger.error(f"Ошибка в асинхронной обработке для {user.username}: {e}")
                raise
                
        except UserWBToken.DoesNotExist:
            logger.warning(f"Токен с ID {token_id} не найден или не активен")
            return f"Token {token_id} not found"
            
        except Exception as e:
            logger.error(f"Ошибка в process_single_user_token для токена {token_id}: {e}")
            
            # Улучшенная логика повторных попыток
            try:
                if should_retry_for_error(str(e)):
                    retry_delay = min(600, 60 * (2 ** self.request.retries))  # Экспоненциальная задержка
                    logger.warning(f"Повторный запуск через {retry_delay} сек (попытка {self.request.retries + 1}/{self.max_retries})")
                    raise self.retry(exc=e, countdown=retry_delay)
                else:
                    logger.error(f"Критическая ошибка для токена {token_id}, повтор не требуется: {e}")
                    update_failed_token_metric(token_id)
                    return f"Critical error for token {token_id}: {e}"
                    
            except MaxRetriesExceededError:
                logger.error(f"Превышено максимальное количество попыток для токена {token_id}")
                update_failed_token_metric(token_id, max_retries=True)
                send_admin_notification(token_id, str(e))
                return f"Max retries exceeded for token {token_id}"
        
        finally:
            # Всегда освобождаем блокировки
            cache.delete(lock_key)
        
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
        '400', '401', '403', '404', '422',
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
        'token not found or not active'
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

async def process_user_advertising_data_async(user, wb_api_token, user_articles, token_id, token_name, interval=1):
    """Асинхронная версия обработки данных с улучшенной обработкой ошибок"""
    
    async def safe_async_operation(operation_name, coroutine, fallback_value=None):
        """Безопасное выполнение асинхронной операции с обработкой ошибок"""
        try:
            result = await coroutine
            return result
        except Exception as e:
            logger.error(f"Ошибка в {operation_name} для пользователя {user.username}: {e}")
            return fallback_value
    
    try:
        if not user_articles:
            logger.warning(f"Нет артикулов для обработки у пользователя {user.username}")
            return True
        
        headers_advertisings = {'Authorization': wb_api_token}
        
        today = datetime.date.today()
        yesterday = today - datetime.timedelta(days=1)
        day_for_start = today - datetime.timedelta(days=interval)
        date_start_str = day_for_start.strftime('%Y-%m-%d')
        date_end_str = yesterday.strftime('%Y-%m-%d')
        
        # Создаем сессию с ограничениями
        timeout = aiohttp.ClientTimeout(total=300)  # 5 минут общий таймаут
        connector = aiohttp.TCPConnector(limit=10, limit_per_host=5)  # Ограничение соединений
        
        async with aiohttp.ClientSession(
            timeout=timeout, 
            connector=connector,
            headers=headers_advertisings
        ) as session:
            
            try:
                # Параллельное выполнение с обработкой ошибок
                tasks = [
                    safe_async_operation(
                        "получение заказов", 
                        get_orders_data_async_with_retry(date_start_str, headers_advertisings, session),
                        []
                    ),
                    safe_async_operation(
                        "получение продаж", 
                        get_sales_data_async_with_retry(date_start_str, headers_advertisings, session),
                        []
                    ),
                    safe_async_operation(
                        "получение кампаний", 
                        make_async_request(session, url_all_campaigns, headers_advertisings, None, 'GET', max_retries=3),
                        None
                    )
                ]
                
                orders_data, sales_data, all_campaigns_response = await asyncio.gather(*tasks)
                
                # Проверяем, есть ли вообще данные для обработки
                critical_data_missing = await check_critical_data_missing(
                    orders_data, sales_data, all_campaigns_response, user.username
                )
                
                if critical_data_missing:
                    logger.error(f"Критическая ошибка: не получены основные данные для пользователя {user.username}")
                    return False
                
                # Фильтрация кампаний
                search_advertIds, rack_advertIds = await safe_async_operation(
                    "фильтрация кампаний",
                    filter_campaigns_by_user_articles(
                        all_campaigns_response.get('adverts', []) if all_campaigns_response else [],
                        user_articles, headers_advertisings, session
                    ),
                    ([], [])
                )
                
                logger.info(f"search_advertIds: {len(search_advertIds)}, rack_advertIds: {len(rack_advertIds)}")
                
                if not search_advertIds and not rack_advertIds:
                    logger.warning("Нет подходящих кампаний для артикулов пользователя")
                    # Продолжаем обработку для других данных
                    search_advertIds, rack_advertIds = [], []
                
                # Параллельно получаем остальные данные
                additional_tasks = [
                    safe_async_operation(
                        "статистика кампаний",
                        get_campaigns_stats_async_with_retry(
                            search_advertIds, rack_advertIds, date_start_str, date_end_str, headers_advertisings, session
                        ),
                        []
                    ),
                    safe_async_operation(
                        "поисковые кампании", 
                        make_batched_requests_async_with_retry(url_info_campaign_nmID, search_advertIds, headers_advertisings, session),
                        []
                    ),
                    safe_async_operation(
                        "кампании на полке",
                        make_batched_requests_async_with_retry(url_info_campaign_nmID, rack_advertIds, headers_advertisings, session),
                        []
                    ),
                    safe_async_operation(
                        "отчет",
                        create_and_get_report_async_with_retry(date_start_str, date_end_str, headers_advertisings, session),
                        None
                    ),
                    safe_async_operation(
                        "карточки товаров",
                        get_product_cart_list_async_with_retry(headers_advertisings, session),
                        {}
                    )
                ]
                
                campaign_stats, search_campaign, rack_campaign, report_data, product_cart_list = await asyncio.gather(*additional_tasks)
                
                # Расчет SPP и выкупов
                avg_spp_by_date_article = calculate_avg_spp(orders_data)
                buyouts_by_date_article = calculate_buyouts_from_sales(sales_data)
                
                logger.info(f"Данные для сохранения: кампании={len(campaign_stats)}, отчет={len(report_data) if report_data else 0}")
                
                # Сохранение в БД
                success = await safe_async_operation(
                    "сохранение в БД",
                    save_user_stats_to_db_async(
                        campaign_stats, search_campaign, rack_campaign, report_data,
                        avg_spp_by_date_article, product_cart_list, token_name, user.id, token_id,
                        date_start_str, date_end_str, buyouts_by_date_article
                    ),
                    False
                )
                
                return success
                
            except Exception as e:
                logger.error(f"Ошибка в основном потоке обработки для {user.username}: {e}")
                return False
            finally:
                await session.close()
            
    except Exception as e:
        logger.error(f"Общая ошибка в async обработке для пользователя {user.username}: {e}")
        return False

# Функции с повторными попытками для критических операций
async def get_orders_data_async_with_retry(date_from, headers, session, max_retries=3):
    """Асинхронно получает данные о заказах с повторными попытками"""
    # Кеширование для идемпотентности
    cache_key = f'orders_{date_from}_{hash(str(headers))}'
    cached_data = cache.get(cache_key)
    if cached_data:
        logger.info(f"Используем кешированные данные заказов для {date_from}")
        return cached_data
        
    for attempt in range(max_retries):
        try:
            orders_data = await get_orders_data_async(date_from, headers, session)
            if orders_data is not None:
                # Сохраняем в кеш на 5 минут
                cache.set(cache_key, orders_data, 300)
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
    # Кеширование для идемпотентности
    cache_key = f'sales_{date_from}_{hash(str(headers))}'
    cached_data = cache.get(cache_key)
    if cached_data:
        logger.info(f"Используем кешированные данные продаж для {date_from}")
        return cached_data
        
    for attempt in range(max_retries):
        try:
            sales_data = await get_sales_data_async(date_from, headers, session)
            if sales_data is not None:
                # Сохраняем в кеш на 5 минут
                cache.set(cache_key, sales_data, 300)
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
    cache_key = f'campaigns_stats_{hash(str(search_advertIds))}_{hash(str(rack_advertIds))}_{date_start}_{date_end}'
    cached_data = cache.get(cache_key)
    if cached_data:
        logger.info(f"Используем кешированные данные статистики кампаний")
        return cached_data
        
    for attempt in range(max_retries):
        try:
            stats_data = await get_campaigns_stats_async(search_advertIds, rack_advertIds, date_start, date_end, headers, session)
            if stats_data is not None:
                cache.set(cache_key, stats_data, 300)  # Кеш на 5 минут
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
    cache_key = f'batched_{url}_{hash(str(advert_ids))}'
    cached_data = cache.get(cache_key)
    if cached_data:
        logger.info(f"Используем кешированные данные батчевых запросов")
        return cached_data
        
    for attempt in range(max_retries):
        try:
            results = await make_batched_requests_async(url, advert_ids, headers, session)
            if results is not None:
                cache.set(cache_key, results, 300)  # Кеш на 5 минут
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
    cache_key = f'report_{date_start}_{date_end}'
    cached_data = cache.get(cache_key)
    if cached_data:
        logger.info(f"Используем кешированные данные отчета")
        return cached_data
        
    for attempt in range(max_retries):
        try:
            report_data = await create_and_get_report_async(date_start, date_end, headers, session)
            if report_data is not None:
                cache.set(cache_key, report_data, 300)  # Кеш на 5 минут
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
    cache_key = f'product_cart_{hash(str(headers))}'
    cached_data = cache.get(cache_key)
    if cached_data:
        logger.info(f"Используем кешированные данные карточек товаров")
        return cached_data
        
    for attempt in range(max_retries):
        try:
            cart_data = await get_product_cart_list_async(headers, session)
            if cart_data is not None:
                cache.set(cache_key, cart_data, 300)  # Кеш на 5 минут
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
    
async def check_critical_data_missing(orders_data, sales_data, all_campaigns_response, username):
    """
    Проверяет, отсутствуют ли критические данные для обработки
    Возвращает True если данные критически недостаточны для обработки
    """
    # Критически важно иметь либо заказы, либо продажи, либо кампании
    has_orders = orders_data and len(orders_data) > 0
    has_sales = sales_data and len(sales_data) > 0
    has_campaigns = all_campaigns_response and 'adverts' in all_campaigns_response and len(all_campaigns_response['adverts']) > 0
    
    # Если нет вообще никаких данных - это критическая ошибка
    if not has_orders and not has_sales and not has_campaigns:
        logger.error(f"Критическая ошибка для {username}: нет заказов, продаж и кампаний")
        return True
    
    # Если есть хоть какие-то данные - продолжаем обработку
    logger.info(f"Данные для {username}: заказы={has_orders}, продажи={has_sales}, кампании={has_campaigns}")
    return False
    
async def get_sales_data_async(date_from, headers, session, max_requests=10):
    """
    Асинхронно получает данные о продажах с пагинацией для больших интервалов
    УЛУЧШЕННАЯ ВЕРСИЯ: защита от бесконечных циклов и оптимизация памяти
    """
    all_sales_data = []
    last_change_date = date_from
    prev_last_change_date = None  # Для отслеживания повторяющихся дат
    request_count = 0
    consecutive_empty_responses = 0  # Счетчик пустых ответов
    max_consecutive_empty = 3  # Максимум пустых ответов подряд
    
    try:
        while request_count < max_requests:
            request_count += 1
            
            params = {
                "dateFrom": last_change_date,
                "flag": 0  # Используем пагинацию по lastChangeDate
            }
            
            logger.info(f"Запрос данных о продажах {request_count} с dateFrom: {last_change_date}")
            
            # Добавляем таймаут для запроса
            try:
                sales_batch = await asyncio.wait_for(
                    make_async_request(session, url_sales, headers, params=params, method='GET'),
                    timeout=60.0  # 60 секунд на запрос
                )
            except asyncio.TimeoutError:
                logger.warning(f"Таймаут запроса продаж {request_count}, пропускаем батч")
                break
            
            # Проверяем корректность ответа
            if not sales_batch or not isinstance(sales_batch, list):
                logger.warning(f"Получен некорректный ответ о продажах: {type(sales_batch)}")
                consecutive_empty_responses += 1
                if consecutive_empty_responses >= max_consecutive_empty:
                    logger.error("Слишком много пустых ответов подряд, прерываем пагинацию")
                    break
                await asyncio.sleep(5)  # Короткая пауза перед повторной попыткой
                continue
            
            # Сбрасываем счетчик пустых ответов при успешном получении данных
            consecutive_empty_responses = 0
            
            # Если получен пустой массив - все данные выгружены
            if len(sales_batch) == 0:
                logger.info("Получен пустой массив - все продажи выгружены")
                break
            
            logger.info(f"Получено {len(sales_batch)} записей о продажах в батче {request_count}")
            
            # Ограничиваем размер батча для избежания переполнения памяти
            MAX_BATCH_SIZE = 100000
            if len(all_sales_data) + len(sales_batch) > MAX_BATCH_SIZE:
                logger.warning(f"Достигнут лимит данных ({MAX_BATCH_SIZE} записей), прерываем пагинацию")
                all_sales_data.extend(sales_batch[:MAX_BATCH_SIZE - len(all_sales_data)])
                break
            
            all_sales_data.extend(sales_batch)
            
            # Проверяем условие выхода по размеру батча
            if len(sales_batch) < 80000:
                logger.info(f"Получен последний батч ({len(sales_batch)} записей)")
                break
            
            # Получаем последнюю дату изменения для следующего запроса
            if not sales_batch:
                logger.warning("Пустой батч, невозможно получить lastChangeDate")
                break
                
            last_record = sales_batch[-1]
            new_last_change_date = last_record.get('lastChangeDate', '')
            
            if not new_last_change_date:
                logger.warning("Не удалось получить lastChangeDate из последней записи")
                break
            
            # 🔥 КРИТИЧЕСКОЕ ИСПРАВЛЕНИЕ: проверка на бесконечный цикл
            if new_last_change_date == prev_last_change_date:
                logger.warning("Обнаружена повторяющаяся дата lastChangeDate, прерываем пагинацию")
                break
                
            if new_last_change_date == last_change_date:
                logger.warning("Дата lastChangeDate не изменилась, прерываем пагинацию")
                break
            
            prev_last_change_date = last_change_date
            last_change_date = new_last_change_date
            
            # Преобразуем дату в правильный формат (убираем время если нужно)
            if 'T' in last_change_date:
                last_change_date = last_change_date.split('T')[0]
            
            logger.info(f"Следующий запрос с lastChangeDate: {last_change_date}")
            
            # Динамическая задержка между запросами для соблюдения лимитов
            delay = min(60, 10 * request_count)  # От 10 до 60 секунд
            await asyncio.sleep(delay)
        
        logger.info(f"Всего получено {len(all_sales_data)} записей о продажах за {request_count} запросов")
        
        # Очищаем память от дубликатов (если есть)
        if all_sales_data:
            unique_sales = remove_duplicate_sales(all_sales_data)
            logger.info(f"После удаления дубликатов: {len(unique_sales)} записей")
            return unique_sales
        else:
            return []
        
    except asyncio.CancelledError:
        logger.warning("Задача получения продаж была отменена")
        return all_sales_data  # Возвращаем то, что успели собрать
    except Exception as e:
        logger.error(f"Критическая ошибка при получении данных о продажах: {e}")
        # Возвращаем собранные данные, даже если произошла ошибка
        return all_sales_data

def remove_duplicate_sales(sales_data):
    """
    Удаляет дубликаты записей о продажах на основе уникальных полей
    """
    if not sales_data:
        return []
    
    seen = set()
    unique_sales = []
    
    for sale in sales_data:
        # Создаем уникальный ключ на основе основных полей
        try:
            key = (
                sale.get('srid', ''),
                sale.get('nmId', ''),
                sale.get('date', ''),
                sale.get('lastChangeDate', ''),
                sale.get('priceWithDisc', 0)
            )
            
            if key not in seen:
                seen.add(key)
                unique_sales.append(sale)
        except (AttributeError, TypeError):
            # Если запись повреждена, все равно добавляем ее
            unique_sales.append(sale)
    
    duplicates_removed = len(sales_data) - len(unique_sales)
    if duplicates_removed > 0:
        logger.info(f"Удалено {duplicates_removed} дубликатов продаж")
    
    return unique_sales
    
def calculate_buyouts_from_sales(sales_data):
    """
    Рассчитывает количество и сумму выкупов из данных о продажах
    """
    buyouts_by_date_article = defaultdict(lambda: {'count': 0, 'sum': 0.0})
    
    if not sales_data or not isinstance(sales_data, list):
        logger.warning("Нет данных о продажах для расчета выкупов")
        return {}
    
    for sale in sales_data:
        try:
            if not isinstance(sale, dict):
                continue
                
            # Проверяем, что это реальная продажа (не возврат и т.д.)
            if not sale.get('isRealization', True):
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
            
            # Используем priceWithDisc как сумму выкупа
            price_with_disc = float(sale.get('priceWithDisc', 2))
            
            # Учитываем только положительные суммы
            if price_with_disc > 0:
                buyouts_by_date_article[(sale_date, nm_id)]['count'] += 1
                buyouts_by_date_article[(sale_date, nm_id)]['sum'] += price_with_disc
                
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
            session, url_info_campaign_nmID, headers, 
            advert_ids, 'POST'
        )
        return response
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
    batch_size = 100
    
    for i in range(0, len(all_advert_ids), batch_size):
        if i > 0:
            await asyncio.sleep(60)  # Асинхронный sleep между батчами
            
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
        response = await make_async_request(session, url, headers, batch, 'POST')
        if response:
            results.extend(response)
    return results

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
                                     avg_spp_by_date_article, product_cart_list, token_name, 
                                     user_id, token_id, date_start_str, date_end_str, buyouts_by_date_article):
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
                                'buyouts_num', 'buyouts_sum', 'openCardCount', 'addToCartCount',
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
                            report_data, article_number, date_str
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
                            total_views=0,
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
    
def get_article_stats_for_date(campaign_stats, search_campaign_dict, rack_campaign_dict, report_data, article_number, date_str):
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
    
    # Обрабатываем данные кампаний - ИСПРАВЛЕННАЯ ЛОГИКА
    if campaign_stats and isinstance(campaign_stats, list):
        for campaign_stat in campaign_stats:
            if not isinstance(campaign_stat, dict):
                continue
                
            advert_id = campaign_stat.get('advertId')
            if not advert_id:
                continue
                
            # Определяем тип кампании
            campaign_type = None
            if advert_id in search_campaign_dict:
                campaign_type = 'search'
            elif advert_id in rack_campaign_dict:
                campaign_type = 'rack'
            
            if not campaign_type:
                continue
                
            # Обрабатываем дни статистики
            days = campaign_stat.get('days', [])
            for day in days:
                if not isinstance(day, dict):
                    continue
                    
                campaign_date = day.get('date', '')
                if 'T' in campaign_date:
                    campaign_date = campaign_date.split('T')[0]
                
                if campaign_date != date_str:
                    continue
                    
                # Обрабатываем приложения
                apps = day.get('apps', [])
                for app in apps:
                    if not isinstance(app, dict):
                        continue
                        
                    # Обрабатываем артикулы
                    nms = app.get('nms', [])
                    for nm in nms:
                        if not isinstance(nm, dict):
                            continue
                            
                        nm_id = str(nm.get('nmId', ''))
                        if nm_id != str(article_number):
                            continue
                            
                        # Извлекаем метрики
                        views = int(nm.get('views', 0))
                        clicks = int(nm.get('clicks', 0))
                        atbs = int(nm.get('atbs', 0))
                        orders = int(nm.get('orders', 0))
                        sum_val = float(nm.get('sum', 0))
                        sum_total = float(nm.get('sum_price', 0))
                        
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
                        stats['adv_expenses'] += sum_val
                        has_data = True
    
    # Если нет данных ни из отчета, ни из кампаний, возвращаем None
    if not has_data:
        return None
    
    # Рассчитываем итоговые показатели
    stats['total_views'] = stats['openCardCount']
    stats['total_clicks'] = stats['clicks_total']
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

def async_to_sync_celery(async_func):
    """
    Упрощенная и безопасная версия для Celery
    """
    @functools.wraps(async_func)
    def wrapper(*args, **kwargs):
        try:
            # Создаем новую event loop для каждого вызова
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                result = loop.run_until_complete(async_func(*args, **kwargs))
                return result
            finally:
                loop.close()
        except Exception as e:
            logger.error(f"Ошибка в async_to_sync_celery: {e}")
            raise
    return wrapper

def create_async_task_with_retry(async_coroutine, max_retries=3, base_delay=1):
    """
    Создает асинхронную задачу с повторными попытками
    """
    async def task_with_retry(*args, **kwargs):
        last_exception = None
        for attempt in range(max_retries):
            try:
                return await async_coroutine(*args, **kwargs)
            except Exception as e:
                last_exception = e
                if attempt < max_retries - 1 and should_retry_for_error(str(e)):
                    wait_time = base_delay * (2 ** attempt)  # Экспоненциальная задержка
                    logger.warning(f"Повтор {attempt + 1}/{max_retries} через {wait_time}сек: {e}")
                    await asyncio.sleep(wait_time)
                    continue
                else:
                    break
        raise last_exception
    
    return task_with_retry

@shared_task
def deleter_statics():
    """
    Идемпотентная задача для очистки устаревших данных
    """
    cutoff_date = datetime.date.today() - datetime.timedelta(days=365)
    deleted_count = Statics.objects.filter(date__lt=cutoff_date).delete()
    logger.info(f"Удалено {deleted_count[0]} устаревших записей статистики")
    return f"Deleted {deleted_count[0]} records"