from celery import shared_task
import requests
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
from asgiref.sync import async_to_sync

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('statistics_app.tasks')

url_all_campaigns = 'https://advert-api.wildberries.ru/adv/v1/promotion/count' # GET
url_info_campaign_nmID = 'https://advert-api.wildberries.ru/adv/v1/promotion/adverts' # POST
url_info_campaign_stats = 'https://advert-api.wildberries.ru/adv/v3/fullstats' # GET
url_create_report = 'https://seller-analytics-api.wildberries.ru/api/v2/nm-report/downloads' # POST
url_orders = 'https://statistics-api.wildberries.ru/api/v1/supplier/orders' # GET
url_product_cart_list = 'https://content-api.wildberries.ru/content/v2/get/cards/list' # POST

async def make_async_request(session, url, headers, data=None, method='GET'):
    try:
        if method.upper() == 'POST':
            async with session.post(url, headers=headers, json=data, timeout=aiohttp.ClientTimeout(total=30)) as response:
                return await response.json()
        else:
            async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=30)) as response:
                return await response.json()
    except Exception as e:
        logger.error(f"Async request error to {url}: {e}")
        return None

@shared_task
def process_all_users_advertising_stats():
    """
    Основная задача для обработки статистики рекламы всех пользователей
    """
    try:
        # Получаем всех активных пользователей с активными токенами
        active_tokens = UserWBToken.objects.filter(is_active=True).select_related('user')
        
        if not active_tokens:
            logger.info("Нет активных токенов для обработки")
            return
        
        logger.info(f"Найдено {active_tokens.count()} активных токенов для обработки")
        
        for token in active_tokens:
            try:
                process_single_user_token.delay(token.id)
                logger.info(f"Задача для токена {token.token_name} пользователя {token.user.username} поставлена в очередь")
            except Exception as e:
                logger.error(f"Ошибка при постановке задачи для токена {token.id}: {e}")
    
    except Exception as e:
        logger.error(f"Ошибка в process_all_users_advertising_stats: {e}")

@shared_task
def process_single_user_token(token_id):
    """
    Обрабатывает статистику для одного токена пользователя
    """
    try:
        token = UserWBToken.objects.get(id=token_id, is_active=True)
        user = token.user
        wb_api_token = token.wb_api_token
        
        logger.info(f"Обработка токена {token.token_name} для пользователя {user.username}")
        
        if not token.token_name:
            logger.warning(f"У пользователя {user.username} нет имени токена")
            return
        
        user_articles = token.articul_numbers
        if not user_articles:
            logger.warning(f"У пользователя {user.username} нет артикулов для токена {token.token_name}")
            return
        
        # Используем асинхронную версию
        success = process_user_advertising_data_async(user, wb_api_token, user_articles, token_id, token.token_name)
        
        if success:
            logger.info(f"Успешно обработана статистика для пользователя {user.username}")
        else:
            logger.error(f"Ошибка при обработке статистики для пользователя {user.username}")
            
    except UserWBToken.DoesNotExist:
        logger.warning(f"Токен с ID {token_id} не найден или не активен")
    except Exception as e:
        logger.error(f"Ошибка в process_single_user_token: {e}")

@async_to_sync
async def process_user_advertising_data_async(user, wb_api_token, user_articles, token_id, token_name):
    """Асинхронная версия обработки данных"""
    try:
        if not user_articles:
            logger.warning(f"Нет артикулов для обработки у пользователя {user.username}")
            return True
        
        headers_advertisings = {'Authorization': wb_api_token}
        
        today = datetime.date.today()
        yesterday = today - datetime.timedelta(days=1)
        date_start_str = yesterday.strftime('%Y-%m-%d')
        date_end_str = yesterday.strftime('%Y-%m-%d')
        
        async with aiohttp.ClientSession() as session:
            # Параллельное выполнение независимых запросов
            orders_task = get_orders_data_async(date_start_str, headers_advertisings, session)
            campaigns_task = make_async_request(session, url_all_campaigns, headers_advertisings, None, 'GET')
            
            orders_data, all_campaigns_response = await asyncio.gather(orders_task, campaigns_task)
            
            if not all_campaigns_response or 'adverts' not in all_campaigns_response:
                logger.error("Ошибка получения кампаний")
                return False
                
            all_campaigns_list = all_campaigns_response.get('adverts', [])
            
            # Фильтрация кампаний (синхронная операция)
            search_advertIds, rack_advertIds = filter_campaigns_by_user_articles(
                all_campaigns_list, user_articles, headers_advertisings
            )
            
            if not search_advertIds and not rack_advertIds:
                return True
            
            # Параллельно получаем остальные данные
            stats_task = get_campaigns_stats_async(
                search_advertIds, rack_advertIds, date_start_str, date_end_str, headers_advertisings, session
            )
            search_task = make_batched_requests_async(url_info_campaign_nmID, search_advertIds, headers_advertisings, session)
            rack_task = make_batched_requests_async(url_info_campaign_nmID, rack_advertIds, headers_advertisings, session)
            report_task = create_and_get_report_async(date_start_str, date_end_str, headers_advertisings, session)
            cart_task = get_product_cart_list_async(headers_advertisings, session)
            
            campaign_stats, search_campaign, rack_campaign, report_data, product_cart_list = await asyncio.gather(
                stats_task, search_task, rack_task, report_task, cart_task,
                return_exceptions=True  # Продолжаем при ошибках в отдельных задачах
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
            
            # Расчет SPP
            avg_spp_by_date_article = calculate_avg_spp(orders_data if orders_data else [])
            
            # Сохранение в БД
            success = save_user_stats_to_db(
                campaign_stats, search_campaign, rack_campaign, report_data,
                avg_spp_by_date_article, product_cart_list, token_name, user.id, token_id
            )
            
            return success
            
    except Exception as e:
        logger.error(f"Ошибка в async обработке для пользователя {user.username}: {e}")
        return False
    
def filter_campaigns_by_user_articles(all_campaigns_list, user_articles, headers):
    """
    Фильтрует кампании по артикулам пользователя
    """
    search_advertIds = []
    rack_advertIds = []
    user_articles_set = set(map(str, user_articles))
    
    for active_campaign in all_campaigns_list:
        if active_campaign['status'] == 9:  # Только активные кампании
            campaign_articles = get_campaign_articles(active_campaign, headers)
            
            # Проверяем есть ли пересечение артикулов кампании с артикулами пользователя
            if campaign_articles and user_articles_set.intersection(campaign_articles):
                if active_campaign['type'] == 9:  # Поисковые кампании
                    for ids in active_campaign['advert_list']:
                        search_advertIds.append(ids['advertId'])
                elif active_campaign['type'] == 8:  # Кампании на полке
                    for ids in active_campaign['advert_list']:
                        rack_advertIds.append(ids['advertId'])
    
    return search_advertIds, rack_advertIds

def get_campaign_articles(campaign, headers):
    """
    Получает артикулы из кампании
    """
    articles = set()
    try:
        if campaign['type'] == 9:  # Поисковые кампании
            for advert in campaign['advert_list']:
                advert_detail = get_advert_detail(advert['advertId'], headers)
                if advert_detail and 'unitedParams' in advert_detail:
                    for param in advert_detail['unitedParams']:
                        articles.update(map(str, param.get('nms', [])))
        elif campaign['type'] == 8:  # Кампании на полке
            for advert in campaign['advert_list']:
                advert_detail = get_advert_detail(advert['advertId'], headers)
                if advert_detail and 'autoParams' in advert_detail:
                    articles.update(map(str, advert_detail['autoParams'].get('nms', [])))
    except Exception as e:
        logger.warning(f"Ошибка получения артикулов кампании: {e}")
    
    return articles

def get_advert_detail(advert_id, headers):
    """
    Получает детальную информацию о рекламном объявлении
    """
    try:
        response = requests.post(
            url_info_campaign_nmID,
            headers=headers,
            json={"id": advert_id}
        )
        if response.status_code == 200:
            return response.json()
    except Exception as e:
        logger.warning(f"Ошибка получения деталей объявления {advert_id}: {e}")
    return None

async def get_campaigns_stats_async(search_advertIds, rack_advertIds, date_start, date_end, headers, session):
    all_advert_ids = search_advertIds + rack_advertIds
    if not all_advert_ids:
        return []
    
    results = []
    for i in range(0, len(all_advert_ids), 100):
        batch = all_advert_ids[i:i+100]
        batch_ids = [str(advert_id) for advert_id in batch]
        
        params = {
            "ids": ','.join(batch_ids),
            "beginDate": date_start,
            "endDate": date_end
        }
        
        response = await make_async_request(session, url_info_campaign_stats, headers, params, 'GET')
        if response:
            results.extend(response)
        await asyncio.sleep(60)  # Асинхронный sleep
    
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
        
        # Создание отчета
        create_response = await make_async_request(
            session, url_create_report, headers, params_for_create_report, 'POST'
        )
        
        if not create_response:
            logger.warning("Ошибка создания отчета")
            return None
        
        # Ждем генерацию отчета
        await asyncio.sleep(3)
        
        # Получение отчета
        url_get_report = f'https://seller-analytics-api.wildberries.ru/api/v2/nm-report/downloads/file/{uuid_string}'
        response_report = await make_async_request(session, url_get_report, headers, None, 'GET')
        
        if response_report and isinstance(response_report, dict):
            # Если это JSON ответ
            return response_report
        else:
            # Если это бинарные данные (ZIP/CSV)
            return await process_zip_report_async(response_report, session)
            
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
            results[nm_id] = [vendor_code, photo_url]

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
                results[nm_id] = [vendor_code, photo_url]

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
    params = {"dateFrom": date_from}
    return await make_async_request(session, url_orders, headers, params, 'GET')
    
def calculate_avg_spp(orders_data):
    """Рассчитывает среднее значение SPP по датам и артикулам"""
    spp_by_date_article = defaultdict(list)
    
    for order in orders_data:
        try:
            # Извлекаем дату из поля date
            order_datetime = datetime.datetime.fromisoformat(order['date'].replace('Z', '+00:00'))
            order_date = order_datetime.strftime('%Y-%m-%d')
            nm_id = order['nmId']
            spp = order.get('spp', 0)
            
            if spp > 0:  # Учитываем только заказы с SPP
                spp_by_date_article[(order_date, nm_id)].append(spp)
                
        except (KeyError, ValueError, TypeError) as e:
            logger.warning(f"Ошибка при обработке заказа: {e}")
            continue
    
    # Рассчитываем среднее SPP для каждой комбинации дата-артикул
    avg_spp_results = {}
    for (date_str, article), spp_values in spp_by_date_article.items():
        if spp_values:
            avg_spp = sum(spp_values) / len(spp_values)
            avg_spp_results[(date_str, str(article))] = round(avg_spp, 2)
    
    logger.info(f"Рассчитано средних SPP для {len(avg_spp_results)} комбинаций дата-артикул")
    return avg_spp_results

def save_user_stats_to_db(campaign_stats, search_campaign, rack_campaign, report_data, avg_spp_by_date_article, product_cart_list, token_name, user_id, token_id):
    """
    Сохраняет статистику пользователя в базу данных
    """
    try:
        with transaction.atomic():
            objects_to_create = []
            # Создаем словари для быстрого доступа к данным кампаний
            search_campaign_dict = {campaign['advertId']: campaign for campaign in search_campaign}
            rack_campaign_dict = {campaign['advertId']: campaign for campaign in rack_campaign}
            
            # Получаем все уникальные даты из статистики
            all_dates = set()
            for campaign_stat in campaign_stats:
                for day in campaign_stat.get('days', []):
                    date_str = day['date'].split('T')[0] if 'T' in day['date'] else day['date']
                    all_dates.add(date_str)
            
            # Получаем все уникальные артикулы из кампаний
            all_articles = set()
            for campaign in search_campaign + rack_campaign:
                if 'autoParams' in campaign and 'nms' in campaign['autoParams']:
                    all_articles.update([str(nm) for nm in campaign['autoParams']['nms']])
                elif 'unitedParams' in campaign:
                    for param in campaign['unitedParams']:
                        all_articles.update([str(nm) for nm in param.get('nms', [])])
            
            # Сохраняем данные для каждой даты и каждого артикула
            for date_str in all_dates:
                for article_number in all_articles:
                    article_stats = get_article_stats_for_date(
                        campaign_stats, search_campaign_dict, rack_campaign_dict, 
                        report_data, article_number, date_str
                    )
                    
                    if article_stats:
                        # Получаем среднее SPP
                        avg_spp = avg_spp_by_date_article.get((date_str, article_number), 0)
                        article_stats['avg_spp'] = avg_spp
                        
                        try:
                            date_obj = datetime.datetime.strptime(date_str, '%Y-%m-%d').date()
                            img_url=product_cart_list.get(int(article_number), ['', ''])[1]
                            article_number_seller=product_cart_list.get(int(article_number), ['', ''])[0]
                            
                            # Сохраняем или обновляем запись
                            obj = Statics(
                                user_id=user_id,
                                token_id=token_id,
                                img_url=img_url,
                                date=date_obj,
                                article_number_WB=article_number,
                                article_number_seller=article_number_seller,
                                token_name=token_name,
                                **article_stats
                            )
                            objects_to_create.append(obj)
                            
                        except Exception as e:
                            logger.error(f"Ошибка при сохранении данных для артикула {article_number} на дату {date_str}: {e}")
                            continue

            if objects_to_create:
                Statics.objects.bulk_create(
                    objects_to_create,
                    update_conflicts=True,
                    update_fields=['adv_expenses', 'clicks_PK', 'views_PK', 'total_num_orders', 'total_sum_orders', 
                                'total_basket', 'basket_PK', 'orders_num_PK', 'orders_sum_PK', 'avg_spp',
                                'views_AYK', 'clicks_AYK', 'basket_AYK', 'orders_AYK', 'cost_AYK',
                                'views_APK', 'clicks_APK', 'basket_APK', 'orders_APK', 'cost_APK',
                                'openCardCount', 'addToCartCount', 'ordersCount', 'ordersSumRub',
                                'buyoutsCount', 'buyoutsSumRub', 'img_url', 'article_number_seller'],
                    unique_fields=['user_id', 'token_id', 'date', 'article_number_WB']
                )
        
        logger.info(f"Успешно сохранена статистика для пользователя {user_id}")
        return True
        
    except Exception as e:
        logger.error(f"Ошибка сохранения статистики пользователя {user_id}: {e}")
        return False
    
def get_article_stats_for_date(campaign_stats, search_campaign_dict, rack_campaign_dict, report_data, article_number, date_str):
    """
    Извлекает статистику для конкретного артикула и даты
    """
    stats = {
        'views': 0, 'clicks': 0, 'sum': 0, 'orders': 0, 'sum_price': 0,
        'atbs': 0, 'canceled': 0, 'views_AYK': 0, 'clicks_AYK': 0,
        'sum_AYK': 0, 'orders_AYK': 0, 'views_APK': 0, 'clicks_APK': 0,
        'sum_APK': 0, 'orders_APK': 0,
        'openCardCount': 0, 'addToCartCount': 0, 'ordersCount': 0,
        'ordersSumRub': 0, 'buyoutsCount': 0, 'buyoutsSumRub': 0
    }
    
    # Обрабатываем campaign_stats
    for campaign_stat in campaign_stats:
        advert_id = campaign_stat['advertId']
        
        # Определяем тип кампании и получаем артикулы
        campaign_type = None
        campaign_articles = []
        
        if advert_id in search_campaign_dict:
            campaign_type = 'search'
            campaign_data = search_campaign_dict[advert_id]
            if 'autoParams' in campaign_data and 'nms' in campaign_data['autoParams']:
                campaign_articles = [str(nm) for nm in campaign_data['autoParams']['nms']]
            elif 'unitedParams' in campaign_data:
                for param in campaign_data['unitedParams']:
                    campaign_articles.extend([str(nm) for nm in param.get('nms', [])])
        
        elif advert_id in rack_campaign_dict:
            campaign_type = 'rack'
            campaign_data = rack_campaign_dict[advert_id]
            if 'autoParams' in campaign_data and 'nms' in campaign_data['autoParams']:
                campaign_articles = [str(nm) for nm in campaign_data['autoParams']['nms']]
        
        # Проверяем, принадлежит ли артикул к этой кампании
        if article_number not in campaign_articles:
            continue
        
        # Обрабатываем дни статистики
        for day in campaign_stat.get('days', []):
            day_date_str = day['date'].split('T')[0] if 'T' in day['date'] else day['date']
            
            if day_date_str != date_str:
                continue
                
            if campaign_type == 'search':
                stats['views_AYK'] += day.get('views', 0)
                stats['clicks_AYK'] += day.get('clicks', 0)
                stats['atbs_AYK'] += day.get('atbs', 0)
                stats['sum_AYK'] += day.get('sum', 0)
                stats['orders_AYK'] += day.get('orders', 0)
                stats['sum_price_AYK'] += day.get('sum_price', 0)
                stats['canceled_AYK'] += day.get('canceled', 0)
            elif campaign_type == 'rack':
                stats['views_APK'] += day.get('views', 0)
                stats['clicks_APK'] += day.get('clicks', 0)
                stats['atbs_APK'] += day.get('atbs', 0)
                stats['sum_APK'] += day.get('sum', 0)
                stats['orders_APK'] += day.get('orders', 0)
                stats['sum_price_APK'] += day.get('sum_price', 0)
                stats['canceled_APK'] += day.get('canceled', 0)
            
            # Общая статистика
            stats['views'] = stats['views_AYK'] + stats['views_APK']
            stats['clicks'] = stats['clicks_AYK'] + stats['clicks_APK']
            stats['sum'] = stats['sum_AYK'] + stats['sum_APK']
            stats['orders'] = stats['orders_AYK'] + stats['orders_APK']
            stats['sum_price'] = stats['sum_price_AYK'] + stats['sum_price_APK']
            stats['atbs'] = stats['atbs_AYK'] + stats['atbs_APK']
            stats['canceled'] = stats['canceled_AYK'] + stats['canceled_APK']
    
    # Обрабатываем report_data
    if report_data:
        for report_item in report_data:
            nm_id = str(report_item.get('nmID', ''))
            dt_value = report_item.get('dt')
            
            if nm_id != article_number:
                continue
            
            # Преобразуем дату в строку формата YYYY-MM-DD
            report_date_str = None
            if isinstance(dt_value, str):
                if 'T' in dt_value:
                    report_date_str = dt_value.split('T')[0]
                else:
                    report_date_str = dt_value
            elif hasattr(dt_value, 'strftime'):
                report_date_str = dt_value.strftime('%Y-%m-%d')
            
            if report_date_str != date_str:
                continue
            
            stats['openCardCount'] += report_item.get('openCardCount', 0)
            stats['addToCartCount'] += report_item.get('addToCartCount', 0)
            stats['ordersCount'] += report_item.get('ordersCount', 0)
            stats['ordersSumRub'] += report_item.get('ordersSumRub', 0)
            stats['buyoutsCount'] += report_item.get('buyoutsCount', 0)
            stats['buyoutsSumRub'] += report_item.get('buyoutsSumRub', 0)
    
    # Если нет данных для этой комбинации артикул-дата, возвращаем None
    if (stats['views'] == 0 and stats['clicks'] == 0 and stats['sum'] == 0 and 
        stats['openCardCount'] == 0 and stats['addToCartCount'] == 0):
        return None
    
    # Формируем данные для сохранения в БД
    return {
        'article_number': article_number,
        'adv_expenses': int(stats['sum']),
        'clicks_PK': int(stats['clicks']),
        'views_PK': int(stats['views']),
        'total_num_orders': int(stats['ordersCount']),
        'total_sum_orders': int(stats['ordersSumRub']),
        'total_clicks': int(stats['openCardCount']),
        'total_basket': int(stats['addToCartCount']),
        'basket_PK': int(stats['atbs']),
        'orders_num_PK': int(stats['orders']),
        'orders_sum_PK': int(stats['sum_price']),
        'buyouts_num': int(stats['buyoutsCount']),
        'buyouts_sum': int(stats['buyoutsSumRub']),
        
        # Данные для поисковых кампаний
        'views_AYK': int(stats['views_AYK']),
        'clicks_AYK': int(stats['clicks_AYK']),
        'basket_AYK': int(stats['atbs_AYK']),
        'orders_AYK': int(stats['orders_AYK']),
        'cost_AYK': int(stats['sum_AYK']),
        
        # Данные для кампаний на полке
        'views_APK': int(stats['views_APK']),
        'clicks_APK': int(stats['clicks_APK']),
        'basket_APK': int(stats['atbs_APK']),
        'orders_APK': int(stats['orders_APK']),
        'cost_APK': int(stats['sum_APK']),
    }

