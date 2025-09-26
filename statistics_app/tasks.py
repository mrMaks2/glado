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

@shared_task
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

@shared_task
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
    """Асинхронная версия обработки данных за указанный период"""
    try:
        if not user_articles:
            logger.warning(f"Нет артикулов для обработки у пользователя {user.username}")
            return True
        
        headers_advertisings = {'Authorization': wb_api_token}
        
        today = datetime.date.today()
        # Используем вчерашний день как конечную дату, чтобы избежать неполных данных
        date_end = today - datetime.timedelta(days=1)
        date_start = today - datetime.timedelta(days=interval)
        
        date_start_str = date_start.strftime('%Y-%m-%d')
        date_end_str = date_end.strftime('%Y-%m-%d')
        
        logger.info(f"Запрашиваем данные с {date_start_str} по {date_end_str}")
        
        async with aiohttp.ClientSession() as session:
            # Параллельное выполнение независимых запросов
            orders_task = get_orders_data_async(date_start_str, headers_advertisings, session)
            campaigns_task = make_async_request(session, url_all_campaigns, headers_advertisings, None, 'GET')
            cart_task = get_product_cart_list_async(headers_advertisings, session)
            
            orders_data, all_campaigns_response, product_cart_list = await asyncio.gather(
                orders_task, campaigns_task, cart_task,
                return_exceptions=True
            )
            
            # Обработка исключений
            if isinstance(orders_data, Exception):
                logger.error(f"Ошибка получения заказов: {orders_data}")
                orders_data = []
            elif not orders_data:
                orders_data = []
                
            if isinstance(all_campaigns_response, Exception) or not all_campaigns_response:
                logger.error("Ошибка получения кампаний")
                all_campaigns_response = {'adverts': []}
                
            if isinstance(product_cart_list, Exception):
                logger.error(f"Ошибка карточек товаров: {product_cart_list}")
                product_cart_list = {}
            
            all_campaigns_list = all_campaigns_response.get('adverts', [])
            logger.info(f"Найдено {len(all_campaigns_list)} видов кампаний")
            
            # Фильтрация кампаний
            search_advertIds, rack_advertIds = await filter_campaigns_by_user_articles(
                all_campaigns_list, user_articles, headers_advertisings, session
            )
            
            logger.info(f"Поисковые кампании: {len(search_advertIds)}, Кампании на полке: {len(rack_advertIds)}")
            
            # Получаем данные отчетов и статистики
            report_task = create_and_get_report_async(date_start_str, date_end_str, headers_advertisings, session)
            stats_task = get_campaigns_stats_async(
                search_advertIds, rack_advertIds, date_start_str, date_end_str, headers_advertisings, session
            )
            
            report_data, campaign_stats = await asyncio.gather(
                report_task, stats_task,
                return_exceptions=True
            )
            
            # Обработка исключений
            if isinstance(report_data, Exception):
                logger.error(f"Ошибка отчета: {report_data}")
                report_data = []
            elif not report_data:
                report_data = []
                
            if isinstance(campaign_stats, Exception):
                logger.error(f"Ошибка статистики: {campaign_stats}")
                campaign_stats = []
            elif not campaign_stats:
                campaign_stats = []
            
            # Получаем данные по кампаниям только если они есть
            search_campaign = []
            rack_campaign = []
            
            if search_advertIds:
                search_campaign = await make_batched_requests_async(
                    url_info_campaign_nmID, search_advertIds, headers_advertisings, session
                )
            
            if rack_advertIds:
                rack_campaign = await make_batched_requests_async(
                    url_info_campaign_nmID, rack_advertIds, headers_advertisings, session
                )
            
            # Расчет SPP
            avg_spp_by_date_article = calculate_avg_spp(orders_data)
            logger.info(f"Рассчитано SPP для {len(avg_spp_by_date_article)} комбинаций дата-артикул")
            
            # Сохранение в БД
            success = await save_user_stats_to_db_async(
                campaign_stats, search_campaign or [], rack_campaign or [], report_data,
                avg_spp_by_date_article, product_cart_list, token_name, user.id, token_id,
                date_start_str, date_end_str
            )
            
            return success
            
    except Exception as e:
        logger.error(f"Ошибка в async обработке для пользователя {user.username}: {e}")
        import traceback
        logger.error(traceback.format_exc())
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
                                     user_id, token_id, date_start_str, date_end_str):
    """
    Улучшенная функция сохранения с обработкой дат и артикулов
    """
    try:
        logger.info(f"Начало сохранения данных для пользователя {user_id} с {date_start_str} по {date_end_str}")
        logger.info(f"Количество campaign_stats: {len(campaign_stats) if campaign_stats else 0}")
        logger.info(f"Количество search_campaign: {len(search_campaign) if search_campaign else 0}")
        logger.info(f"Количество rack_campaign: {len(rack_campaign) if rack_campaign else 0}")
        logger.info(f"Количество report_data: {len(report_data) if report_data else 0}")
        
        # Проверяем структуру данных
        if campaign_stats and len(campaign_stats) > 0:
            sample_stat = campaign_stats[0]
            logger.info(f"Пример campaign_stat: advertId={sample_stat.get('advertId')}, days={len(sample_stat.get('days', []))}")
            if sample_stat.get('days'):
                sample_day = sample_stat['days'][0]
                logger.info(f"Пример day: date={sample_day.get('date')}, apps={len(sample_day.get('apps', []))}")
                if sample_day.get('apps'):
                    sample_app = sample_day['apps'][0]
                    logger.info(f"Пример app: appType={sample_app.get('appType')}, nms={len(sample_app.get('nms', []))}")
                    if sample_app.get('nms'):
                        sample_nm = sample_app['nms'][0]
                        logger.info(f"Пример nm: nmId={sample_nm.get('nmId')}, views={sample_nm.get('views')}")
        
        @sync_to_async
        def save_to_db(objects_to_create):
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
            
            # Из product_cart_list
            if product_cart_list:
                all_articles.update([str(nm_id) for nm_id in product_cart_list.keys()])
                logger.info(f"Артикулы из product_cart_list: {len(all_articles)}")
            
            # Из report_data
            if report_data and isinstance(report_data, list):
                report_articles = set()
                for report_item in report_data:
                    nm_id = str(report_item.get('nmID', ''))
                    if nm_id and nm_id != 'nan':
                        report_articles.add(nm_id)
                all_articles.update(report_articles)
                logger.info(f"Артикулы из report_data: {len(report_articles)}")
            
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
                            total_views=article_stats.get('openCardCount', 0),
                            total_clicks=0,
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
                            buyouts_num=article_stats.get('buyouts_num', 0),
                            buyouts_sum=article_stats.get('buyouts_sum', 0),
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
        'buyoutsCount': 0,
        'buyoutsSumRub': 0,
        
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
                    report_date = datetime.datetime.strptime(report_date, '%Y-%m-%d').strftime('%Y-%m-%d')
                elif hasattr(report_date, 'strftime'):
                    report_date = report_date.strftime('%Y-%m-%d')
                
                if report_date == date_str and str(report_item.get('nmID', '')) == str(article_number):
                    stats['openCardCount'] = int(report_item.get('openCardCount', 0))
                    stats['addToCartCount'] = int(report_item.get('addToCartCount', 0))
                    stats['ordersCount'] = int(report_item.get('ordersCount', 0))
                    stats['ordersSumRub'] = float(report_item.get('ordersSumRub', 0))
                    stats['buyoutsCount'] = int(report_item.get('buyoutsCount', 0))
                    stats['buyoutsSumRub'] = float(report_item.get('buyoutsSumRub', 0))
                    has_data = True
                    break
            except (ValueError, TypeError) as e:
                logger.warning(f"Ошибка обработки отчета для {article_number}: {e}")
                continue
    
    # Обрабатываем данные кампаний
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
            
            if not campaign_type:
                continue
                
            for day in campaign_stat.get('days', []):
                try:
                    campaign_date = day.get('date', '')
                    if campaign_date == date_str:
                        for app in day.get('apps', []):
                            for nm in app.get('nms', []):
                                if str(nm.get('nmId', '')) == str(article_number):
                                    views = int(nm.get('views', 0))
                                    clicks = int(nm.get('clicks', 0))
                                    atbs = int(nm.get('atbs', 0))
                                    orders = int(nm.get('orders', 0))
                                    sum_val = float(nm.get('sum', 0))
                                    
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
                                    stats['sum_total'] += sum_val
                                    stats['adv_expenses'] += sum_val
                                    has_data = True
                                    
                except (ValueError, TypeError) as e:
                    logger.warning(f"Ошибка обработки кампании {advert_id}: {e}")
                    continue
    
    # Если нет данных ни из отчета, ни из кампаний, возвращаем None
    if not has_data:
        return None
    
    # Рассчитываем итоговые показатели
    stats['total_views'] = stats['openCardCount'] + stats['views_total']
    stats['total_clicks'] = stats['clicks_total']
    stats['total_basket'] = stats['addToCartCount'] + stats['atbs_total']
    stats['total_num_orders'] = stats['ordersCount'] + stats['orders_total']
    stats['total_sum_orders'] = stats['ordersSumRub'] + stats['sum_total']
    
    # Показатели по PK (общие рекламные)
    stats['views_PK'] = stats['views_total']
    stats['clicks_PK'] = stats['clicks_total']
    stats['basket_PK'] = stats['atbs_total']
    stats['orders_num_PK'] = stats['orders_total']
    stats['orders_sum_PK'] = stats['sum_total']
    
    # Дополнительные поля
    stats['buyouts_num'] = stats['buyoutsCount']
    stats['buyouts_sum'] = stats['buyoutsSumRub']
    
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
    """Преобразует список кампаний в словарь для быстрого поиска по advertId"""
    campaign_dict = {}
    for campaign in campaigns_list:
        advert_id = campaign.get('advertId')
        if advert_id:
            campaign_dict[advert_id] = campaign
    return campaign_dict

# @shared_task
def deleter_statics():
    cutoff_date = datetime.date.today() - datetime.timedelta(days=365)
    Statics.objects.filter(date__lt=cutoff_date).delete()