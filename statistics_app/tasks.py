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

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('statistics_app.tasks')

url_all_campaigns = 'https://advert-api.wildberries.ru/adv/v1/promotion/count' # GET
url_info_campaign_nmID = 'https://advert-api.wildberries.ru/adv/v1/promotion/adverts' # POST
url_info_campaign_stats = 'https://advert-api.wildberries.ru/adv/v3/fullstats' # GET
url_create_report = 'https://seller-analytics-api.wildberries.ru/api/v2/nm-report/downloads' # POST
url_orders = 'https://statistics-api.wildberries.ru/api/v1/supplier/orders' # GET
url_product_cart_list = 'https://content-api.wildberries.ru/content/v2/get/cards/list' # POST

async def make_async_request(session, url, headers, data=None, method='GET', expect_json=True, params=None):
    try:
        if method.upper() == 'POST':
            async with session.post(url, headers=headers, json=data, timeout=aiohttp.ClientTimeout(total=30)) as response:
                if expect_json:
                    return await response.json()
                else:
                    return await response.read()  # Для бинарных данных
        else:
            async with session.get(url, headers=headers, params=params, timeout=aiohttp.ClientTimeout(total=30)) as response:
                if expect_json:
                    return await response.json()
                else:
                    return await response.read()  # Для бинарных данных
    except Exception as e:
        logger.error(f"Async request error to {url}: {e}")
        return None

# @shared_task
def process_all_users_advertising_stats(interval=1, token_id=None):
    """
    Основная задача для обработки статистики рекламы всех пользователей
    """
    try:
        # Получаем всех активных пользователей с активными токенами
        if token_id:
            try:
                token = UserWBToken.objects.get(id=token_id, is_active=True)
                active_tokens = [token]
            except UserWBToken.DoesNotExist:
                logger.warning(f"Токен с ID {token_id} не найден или не активен")
                return
        else:
            active_tokens = UserWBToken.objects.filter(is_active=True).select_related('user')
        
        if not active_tokens:
            logger.info("Нет активных токенов для обработки")
            return
        
        logger.info(f"Найдено {len(active_tokens)} активных токенов для обработки")
        
        for token in active_tokens:
            try:
                process_single_user_token.delay(token.id, interval)
                logger.info(f"Задача для токена {token.token_name} пользователя {token.user.username} поставлена в очередь")
            except Exception as e:
                logger.error(f"Ошибка при постановке задачи для токена {token.id}: {e}")
    
    except Exception as e:
        logger.error(f"Ошибка в process_all_users_advertising_stats: {e}")

# @shared_task
def process_single_user_token(token_id, interval):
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
        
        # Запускаем асинхронную обработку через asyncio.run
        try:
            success = asyncio.run(process_user_advertising_data_async(user, wb_api_token, user_articles, token_id, token.token_name, interval))
            
            if success:
                logger.info(f"Успешно обработана статистика для пользователя {user.username}")
            else:
                logger.error(f"Ошибка при обработке статистики для пользователя {user.username}")
                
        except RuntimeError as e:
            if "asyncio.run() cannot be called from a running event loop" in str(e):
                # Если уже в event loop, используем существующий
                loop = asyncio.get_event_loop()
                success = loop.run_until_complete(process_user_advertising_data_async(user, wb_api_token, user_articles, token_id, token.token_name, interval))
            else:
                raise e
            
    except UserWBToken.DoesNotExist:
        logger.warning(f"Токен с ID {token_id} не найден или не активен")
    except Exception as e:
        logger.error(f"Ошибка в process_single_user_token: {e}")

async def process_user_advertising_data_async(user, wb_api_token, user_articles, token_id, token_name, interval=1):
    """Асинхронная версия обработки данных"""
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
        
        async with aiohttp.ClientSession() as session:
            # Параллельное выполнение независимых запросов
            orders_task = get_orders_data_async(date_start_str, headers_advertisings, session)
            campaigns_task = make_async_request(session, url_all_campaigns, headers_advertisings, None, 'GET')
            
            orders_data, all_campaigns_response = await asyncio.gather(orders_task, campaigns_task)
            
            # Исправление: проверяем orders_data
            if not orders_data:
                logger.warning("Не удалось получить данные заказов")
                orders_data = []
            
            if not all_campaigns_response or 'adverts' not in all_campaigns_response:
                logger.error("Ошибка получения кампаний")
                return False
                
            all_campaigns_list = all_campaigns_response.get('adverts', [])
            logger.info(f"all_campaigns_list: {len(all_campaigns_list)} видов кампаний")
            
            # Фильтрация кампаний
            search_advertIds, rack_advertIds = await filter_campaigns_by_user_articles(
                all_campaigns_list, user_articles, headers_advertisings, session
            )
            
            logger.info(f"search_advertIds: {len(search_advertIds)}, rack_advertIds: {len(rack_advertIds)}")
            
            if not search_advertIds and not rack_advertIds:
                logger.warning("Нет подходящих кампаний для артикулов пользователя")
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
            
            # Расчет SPP
            avg_spp_by_date_article = calculate_avg_spp(orders_data)
            logger.info(f"avg_spp_by_date_article: {len(avg_spp_by_date_article)} записей")
            
            # Сохранение в БД - теперь асинхронно
            success = await save_user_stats_to_db_async(
                campaign_stats, search_campaign, rack_campaign, report_data,
                avg_spp_by_date_article, product_cart_list, token_name, user.id, token_id
            )
            
            return success
            
    except Exception as e:
        logger.error(f"Ошибка в async обработке для пользователя {user.username}: {e}")
        return False
    
async def filter_campaigns_by_user_articles(all_campaigns_list, user_articles, headers, session):
    """
    Асинхронно фильтрует кампании по артикулам пользователя
    """
    search_advertIds = []
    rack_advertIds = []
    user_articles_set = set(map(str, user_articles))

    logger.info(f"Количество артикулов пользователя: {len(user_articles_set)}")
    
    for active_campaign in all_campaigns_list:
        if active_campaign.get('status') == 9:  # Только активные и приостановленные кампании
            campaign_articles = await get_campaign_articles_async(active_campaign, headers, session)
            
            # Проверяем есть ли пересечение артикулов кампании с артикулами пользователя
            if campaign_articles and user_articles_set.intersection(campaign_articles):
                if active_campaign.get('type') == 9:  # Поисковые кампании
                    for advert in active_campaign.get('advert_list', []):
                        if 'advertId' in advert:
                            search_advertIds.append(advert['advertId'])
                elif active_campaign.get('type') == 8:  # Кампании на полке
                    for advert in active_campaign.get('advert_list', []):
                        if 'advertId' in advert:
                            rack_advertIds.append(advert['advertId'])
    
    return search_advertIds, rack_advertIds

async def get_campaign_articles_async(campaign, headers, session):
    """
    Асинхронно получает артикулы из кампании
    """
    articles = set()
    advert_ids = []
    try:
        campaign_type = campaign.get('type')
        
        for advert in campaign.get('advert_list', []):
            if 'advertId' not in advert:
                continue
            advert_ids.append(advert.get('advertId'))
                
        advert_detail = await get_advert_detail_async(advert_ids, headers, session)
        if not advert_detail:
            logger.info('Список advert_detail пуст')
            return articles
                
        for advert in advert_detail:
            if campaign_type == 9:  # Поисковые кампании
                if 'unitedParams' in advert:
                    for param in advert['unitedParams']:
                        articles.update(map(str, param.get('nms', [])))
            elif campaign_type == 8:  # Кампании на полке
                if 'autoParams' in advert:
                    articles.update(map(str, advert.get('autoParams', {}).get('nms', [])))
                    
    except Exception as e:
        logger.warning(f"Ошибка получения артикулов кампании: {e}")
    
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
    all_advert_ids = search_advertIds + rack_advertIds
    if not all_advert_ids:
        return []
    
    results = []
    for i in range(0, len(all_advert_ids), 100):
        if i > 0:
            await asyncio.sleep(60)  # Асинхронный sleep
        batch = all_advert_ids[i:i+100]
        batch_ids = [str(advert_id) for advert_id in batch]
        
        params = {
            "ids": ','.join(batch_ids),
            "beginDate": date_start,
            "endDate": date_end
        }
        
        response = await make_async_request(session, url_info_campaign_stats, headers, 'GET', params=params)
        if response:
            results.extend(response)
        
    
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
            product_name = resp.get('subjectName', '')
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
                product_name = resp.get('subjectName', '')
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
    params = {"dateFrom": date_from}
    return await make_async_request(session, url_orders, headers, params, 'GET')
    
def calculate_avg_spp(orders_data):
    """Рассчитывает среднее значение SPP по датам и артикулам"""
    spp_by_date_article = defaultdict(list)
    
    if not orders_data or not isinstance(orders_data, list):
        logger.warning("Нет данных заказов для расчета SPP")
        return {}
    
    for order in orders_data:
        try:
            if not isinstance(order, dict):
                continue
                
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

async def save_user_stats_to_db_async(campaign_stats, search_campaign, rack_campaign, report_data, 
                                     avg_spp_by_date_article, product_cart_list, token_name, 
                                     user_id, token_id):
    """
    Асинхронно сохраняет статистику пользователя в базу данных
    
    Args:
        campaign_stats: Статистика по кампаниям
        search_campaign: Данные поисковых кампаний
        rack_campaign: Данные кампаний на полке
        report_data: Данные из отчета
        avg_spp_by_date_article: Средние значения SPP
        product_cart_list: Список карточек товаров
        token_name: Название токена
        user_id: ID пользователя
        token_id: ID токена
    
    Returns:
        bool: True если сохранение успешно, False если есть ошибки
    """
    try:
        logger.info(f"Начало сохранения данных для пользователя {user_id}")
        
        # 1. Создаем асинхронную обертку для сохранения в БД
        @sync_to_async
        def save_to_db(objects_to_create):
            """
            Синхронная функция для массового сохранения объектов в БД
            Выполняется в отдельном потоке чтобы не блокировать event loop
            """
            try:
                with transaction.atomic():  # Транзакция для атомарности
                    if objects_to_create:
                        # Массовое создание/обновление записей
                        created_count = Statics.objects.bulk_create(
                            objects_to_create,
                            update_conflicts=True,
                            update_fields=[
                                'adv_expenses', 'clicks_PK', 'views_PK', 'total_num_orders', 'total_sum_orders', 
                                'total_basket', 'basket_PK', 'orders_num_PK', 'orders_sum_PK', 'avg_spp',
                                'views_AYK', 'clicks_AYK', 'basket_AYK', 'orders_AYK', 'cost_AYK',
                                'views_APK', 'clicks_APK', 'basket_APK', 'orders_APK', 'cost_APK',
                                'buyouts_num', 'buyouts_sum', 'openCardCount', 'addToCartCount',
                                'img_url', 'article_number_seller', 'token_name'
                            ],
                            unique_fields=['user_id', 'token_id', 'date', 'article_number_WB']
                        )
                        logger.info(f"Успешно сохранено {len(created_count)} записей")
                        return len(created_count)
                    return 0
            except Exception as e:
                logger.error(f"Ошибка при сохранении в БД: {e}")
                return 0
        
        # 2. Синхронная функция для подготовки данных (выполняется в отдельном потоке)
        def prepare_data_sync():
            """
            Синхронная подготовка данных для сохранения.
            Вся сложная логика обработки выполняется синхронно.
            """
            objects_to_create = []
            
            # Создаем словари для быстрого доступа к данным кампаний
            search_campaign_dict = {campaign['advertId']: campaign for campaign in search_campaign if 'advertId' in campaign}
            rack_campaign_dict = {campaign['advertId']: campaign for campaign in rack_campaign if 'advertId' in campaign}
            
            logger.info(f"search_campaign_dict: {len(search_campaign_dict)} записей")
            logger.info(f"rack_campaign_dict: {len(rack_campaign_dict)} записей")
            
            # Получаем все уникальные даты из статистики
            all_dates = set()
            if campaign_stats:
                for campaign_stat in campaign_stats:
                    for day in campaign_stat.get('days', []):
                        date_str = day['date'].split('T')[0] if 'T' in day['date'] else day['date']
                        all_dates.add(date_str)
            
            logger.info(f"Даты из campaign_stats: {all_dates}")
            
            # Получаем все уникальные артикулы из кампаний
            all_articles = set()
            
            # Из поисковых кампаний
            for campaign in search_campaign:
                if 'autoParams' in campaign and 'nms' in campaign['autoParams']:
                    all_articles.update([str(nm) for nm in campaign['autoParams']['nms']])
                elif 'unitedParams' in campaign:
                    for param in campaign['unitedParams']:
                        all_articles.update([str(nm) for nm in param.get('nms', [])])
            
            # Из кампаний на полке
            for campaign in rack_campaign:
                if 'autoParams' in campaign and 'nms' in campaign['autoParams']:
                    all_articles.update([str(nm) for nm in campaign['autoParams']['nms']])
                elif 'unitedParams' in campaign:
                    for param in campaign['unitedParams']:
                        all_articles.update([str(nm) for nm in param.get('nms', [])])
            
            logger.info(f"Артикулы из кампаний: {all_articles}")
            
            # Если нет артикулов из кампаний, пробуем получить из report_data
            if not all_articles and report_data and isinstance(report_data, list):
                for report_item in report_data:
                    nm_id = str(report_item.get('nmID', ''))
                    if nm_id:
                        all_articles.add(nm_id)
            
            logger.info(f"Артикулы после добавления из report_data: {all_articles}")
            
            # Если все еще нет артикулов, пробуем получить из product_cart_list
            if not all_articles and product_cart_list:
                all_articles.update([str(nm_id) for nm_id in product_cart_list.keys()])
            
            logger.info(f"Артикулы после добавления из product_cart_list: {all_articles}")
            
            # Если все еще нет артикулов, возвращаем пустой список
            if not all_articles:
                logger.warning(f"Нет артикулов для сохранения для пользователя {user_id}")
                return []
            
            # Если нет дат, используем вчерашнюю дату
            if not all_dates:
                yesterday = datetime.date.today() - datetime.timedelta(days=1)
                all_dates.add(yesterday.strftime('%Y-%m-%d'))
                logger.info(f"Используем дату по умолчанию: {all_dates}")
            
            logger.info(f"Все даты для обработки: {all_dates}")
            logger.info(f"Все артикулы для обработки: {len(all_articles)}")
            
            # 3. Основной цикл подготовки объектов для сохранения
            for date_str in all_dates:
                for article_number in all_articles:
                    try:
                        # Получаем статистику для конкретного артикула и даты
                        article_stats = get_article_stats_for_date(
                            campaign_stats, search_campaign_dict, rack_campaign_dict, 
                            report_data, article_number, date_str
                        )
                        
                        # Если нет статистики, создаем объект с нулевыми значениями
                        if article_stats is None:
                            article_stats = create_empty_stats()
                        
                        # Получаем среднее SPP - исправляем получение
                        avg_spp = avg_spp_by_date_article.get((date_str, str(article_number)), 0) or 0
                        article_stats['avg_spp'] = float(avg_spp)  # Преобразуем в float
                        
                        # Преобразуем строку даты в объект date
                        date_obj = datetime.datetime.strptime(date_str, '%Y-%m-%d').date()
                        
                        # Получаем данные из product_cart_list
                        try:
                            product_data = product_cart_list.get(int(article_number), ['', ''])
                        except (ValueError, TypeError):
                            product_data = ['', '']
                            
                        article_number_seller = product_data[0] if len(product_data) > 0 else ''
                        img_url = product_data[1] if len(product_data) > 1 else ''
                        product_name = product_data[2] if len(product_data) > 2 else ''
                        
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
                            
                            # Общие показатели (ВСЕ данные по товару из отчета)
                            total_views=article_stats.get('openCardCount', 0),      # Показы всего = открытия карточки
                            total_clicks=0,                                         # Клики всего (не из отчета)
                            total_basket=article_stats.get('total_basket', 0),      # Корзина всего = добавления в корзину
                            total_num_orders=article_stats.get('total_num_orders', 0),  # Общее количество заказов
                            total_sum_orders=article_stats.get('total_sum_orders', 0),  # Общая сумма заказов
                            
                            # Рекламные показатели (только из рекламных кампаний)
                            adv_expenses=article_stats.get('adv_expenses', 0),      # Расходы на рекламу
                            views_PK=article_stats.get('views_PK', 0),              # Показы из рекламы
                            clicks_PK=article_stats.get('clicks_PK', 0),            # Клики из рекламы
                            basket_PK=article_stats.get('basket_PK', 0),            # Корзина из рекламы
                            orders_num_PK=article_stats.get('orders_num_PK', 0),    # Заказы из рекламы
                            orders_sum_PK=article_stats.get('orders_sum_PK', 0),    # Сумма заказов из рекламы
                            
                            # Поисковые кампании (AYK)
                            views_AYK=article_stats.get('views_AYK', 0),
                            clicks_AYK=article_stats.get('clicks_AYK', 0),
                            basket_AYK=article_stats.get('basket_AYK', 0),
                            orders_AYK=article_stats.get('orders_AYK', 0),
                            cost_AYK=article_stats.get('cost_AYK', 0),
                            
                            # Кампании на полке (APK)
                            views_APK=article_stats.get('views_APK', 0),
                            clicks_APK=article_stats.get('clicks_APK', 0),
                            basket_APK=article_stats.get('basket_APK', 0),
                            orders_APK=article_stats.get('orders_APK', 0),
                            cost_APK=article_stats.get('cost_APK', 0),
                            
                            # Дополнительные метрики из отчета
                            avg_spp=article_stats.get('avg_spp', 0),                # Среднее значение СПП
                            buyouts_num=article_stats.get('buyouts_num', 0),        # Количество выкупов
                            buyouts_sum=article_stats.get('buyouts_sum', 0),        # Сумма выкупов
                            openCardCount=article_stats.get('openCardCount', 0),    # Открытия карточки
                            addToCartCount=article_stats.get('addToCartCount', 0),  # Добавления в корзину
                        )
                        
                        objects_to_create.append(obj)
                        
                    except Exception as e:
                        logger.error(f"Ошибка при подготовке данных для артикула {article_number} на дату {date_str}: {e}")
                        continue
            
            logger.info(f"Подготовлено объектов для сохранения: {len(objects_to_create)}")
            return objects_to_create
        
        def create_empty_stats():
            """Создает словарь с нулевыми значениями статистики"""
            return {
                'adv_expenses': 0,
                'clicks_PK': 0,
                'views_PK': 0,
                'total_num_orders': 0,
                'total_sum_orders': 0,
                'total_basket': 0,
                'basket_PK': 0,
                'orders_num_PK': 0,
                'orders_sum_PK': 0,
                'buyouts_num': 0,
                'buyouts_sum': 0,
                'views_AYK': 0,
                'clicks_AYK': 0,
                'basket_AYK': 0,
                'orders_AYK': 0,
                'cost_AYK': 0,
                'views_APK': 0,
                'clicks_APK': 0,
                'basket_APK': 0,
                'orders_APK': 0,
                'cost_APK': 0,
                'openCardCount': 0,
                'addToCartCount': 0,
            }
        
        # 4. Асинхронно выполняем подготовку данных
        objects_to_create = await sync_to_async(prepare_data_sync)()
        
        # 5. Асинхронно сохраняем данные в БД
        if objects_to_create:
            saved_count = await save_to_db(objects_to_create)
            logger.info(f"Создано {saved_count} записей для пользователя {user_id}")
            return saved_count > 0
        else:
            logger.warning(f"Нет объектов для создания для пользователя {user_id}")
            return False
        
    except Exception as e:
        logger.error(f"Критическая ошибка сохранения статистики пользователя {user_id}: {e}")
        import traceback
        logger.error(traceback.format_exc())
        return False
    
def get_article_stats_for_date(campaign_stats, search_campaign_dict, rack_campaign_dict, report_data, article_number, date_str):
    """
    Извлекает статистику для конкретного артикула и даты
    """
    # Инициализируем статистику
    stats = {
        # Общие показатели (из отчета) - ВСЕ данные по товару
        'openCardCount': 0,        # Показы всего (открытия карточки)
        'addToCartCount': 0,       # Добавления в корзину всего
        'ordersCount': 0,          # Общее количество заказов
        'ordersSumRub': 0,         # Общая сумма заказов
        'buyoutsCount': 0,         # Количество выкупов
        'buyoutsSumRub': 0,        # Сумма выкупов
        
        # Рекламные показатели (только из кампаний)
        'views_total': 0,          # Показы из рекламы
        'clicks_total': 0,         # Клики из рекламы
        'atbs_total': 0,           # Добавления в корзину из рекламы
        'orders_total': 0,         # Заказы из рекламы
        'sum_total': 0,            # Сумма заказов из рекламы
        
        # Поисковые кампании (AYK)
        'views_AYK': 0,
        'clicks_AYK': 0,
        'atbs_AYK': 0,
        'orders_AYK': 0,
        'sum_AYK': 0,
        
        # Кампании на полке (APK)
        'views_APK': 0,
        'clicks_APK': 0,
        'atbs_APK': 0,
        'orders_APK': 0,
        'sum_APK': 0,
    }
    
    # 1. Обрабатываем данные из рекламных кампаний (только рекламные метрики)
    if campaign_stats:
        for campaign_stat in campaign_stats:
            advert_id = campaign_stat.get('advertId')
            if not advert_id:
                continue
                
            # Определяем тип кампании
            campaign_type = None
            if advert_id in search_campaign_dict:
                campaign_type = 'search'
            elif advert_id in rack_campaign_dict:
                campaign_type = 'rack'
            else:
                continue
                
            # Обрабатываем дни статистики
            for day in campaign_stat.get('days', []):
                day_date = day.get('date', '')
                if not day_date:
                    continue
                    
                # Преобразуем дату в строку
                if isinstance(day_date, str):
                    day_date_str = day_date.split('T')[0] if 'T' in day_date else day_date
                else:
                    continue
                    
                if day_date_str != date_str:
                    continue
                    
                # Суммируем статистику по типам кампаний
                views = day.get('views', 0)
                clicks = day.get('clicks', 0)
                atbs = day.get('atbs', 0)
                orders = day.get('orders', 0)
                sum_val = day.get('sum', 0)
                
                if campaign_type == 'search':
                    stats['views_AYK'] += views
                    stats['clicks_AYK'] += clicks
                    stats['atbs_AYK'] += atbs
                    stats['orders_AYK'] += orders
                    stats['sum_AYK'] += sum_val
                elif campaign_type == 'rack':
                    stats['views_APK'] += views
                    stats['clicks_APK'] += clicks
                    stats['atbs_APK'] += atbs
                    stats['orders_APK'] += orders
                    stats['sum_APK'] += sum_val
        
        # Общая рекламная статистика (только из кампаний)
        stats['views_total'] = stats['views_AYK'] + stats['views_APK']
        stats['clicks_total'] = stats['clicks_AYK'] + stats['clicks_APK']
        stats['atbs_total'] = stats['atbs_AYK'] + stats['atbs_APK']
        stats['orders_total'] = stats['orders_AYK'] + stats['orders_APK']
        stats['sum_total'] = stats['sum_AYK'] + stats['sum_APK']
    
    # 2. Обрабатываем report_data (общие показатели по товару)
    if report_data and isinstance(report_data, list):
        for report_item in report_data:
            # Преобразуем nmID к строке для сравнения
            nm_id = str(report_item.get('nmID', ''))
            if nm_id != str(article_number):
                continue
                
            dt_value = report_item.get('dt')
            report_date_str = None
            
            # Обрабатываем разные форматы даты
            if isinstance(dt_value, str):
                report_date_str = dt_value.split('T')[0] if 'T' in dt_value else dt_value
            elif hasattr(dt_value, 'strftime'):
                report_date_str = dt_value.strftime('%Y-%m-%d')
            elif dt_value is None:
                continue
            else:
                # Пробуем преобразовать другие форматы
                try:
                    report_date_str = str(dt_value).split('T')[0] if 'T' in str(dt_value) else str(dt_value)
                except:
                    continue
                
            if report_date_str != date_str:
                continue
                
            # Суммируем общие показатели (не рекламные)
            stats['openCardCount'] += int(report_item.get('openCardCount', 0) or 0)
            stats['addToCartCount'] += int(report_item.get('addToCartCount', 0) or 0)
            stats['ordersCount'] += int(report_item.get('ordersCount', 0) or 0)
            stats['ordersSumRub'] += float(report_item.get('ordersSumRub', 0) or 0)
            stats['buyoutsCount'] += int(report_item.get('buyoutsCount', 0) or 0)
            stats['buyoutsSumRub'] += float(report_item.get('buyoutsSumRub', 0) or 0)
    
    # Если нет данных, возвращаем None
    if all(value == 0 for value in stats.values()):
        logger.info(f"Нет данных для артикула {article_number} на дату {date_str}")
        return None
    
    # Возвращаем разделенные данные
    return {
        # Общие показатели (из отчета) - ВСЕ данные по товару
        'total_num_orders': int(stats['ordersCount']),
        'total_sum_orders': int(stats['ordersSumRub']),
        'total_basket': int(stats['addToCartCount']),
        'buyouts_num': int(stats['buyoutsCount']),
        'buyouts_sum': int(stats['buyoutsSumRub']),
        'openCardCount': int(stats['openCardCount']),
        'addToCartCount': int(stats['addToCartCount']),
        
        # Рекламные показатели (только из кампаний) - только рекламные данные
        'adv_expenses': int(stats['sum_total']),      # Расходы на рекламу
        'views_PK': int(stats['views_total']),        # Показы из рекламы
        'clicks_PK': int(stats['clicks_total']),      # Клики из рекламы
        'basket_PK': int(stats['atbs_total']),        # Добавления в корзину из рекламы
        'orders_num_PK': int(stats['orders_total']),  # Заказы из рекламы
        'orders_sum_PK': int(stats['sum_total']),     # Сумма заказов из рекламы
        
        # Данные для поисковых кампаний (AYK)
        'views_AYK': int(stats['views_AYK']),
        'clicks_AYK': int(stats['clicks_AYK']),
        'basket_AYK': int(stats['atbs_AYK']),
        'orders_AYK': int(stats['orders_AYK']),
        'cost_AYK': int(stats['sum_AYK']),
        
        # Данные для кампаний на полке (APK)
        'views_APK': int(stats['views_APK']),
        'clicks_APK': int(stats['clicks_APK']),
        'basket_APK': int(stats['atbs_APK']),
        'orders_APK': int(stats['orders_APK']),
        'cost_APK': int(stats['sum_APK']),
    }

# @shared_task
def deleter_statics():
    cutoff_date = datetime.date.today() - datetime.timedelta(days=365)
    Statics.objects.filter(date__lt=cutoff_date).delete()