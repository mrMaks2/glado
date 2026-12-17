import datetime
from celery import shared_task
from common.wb_transport import simulator_url
from .forms import STOCKS_UNAVAILABLE
import logging
from statistics_app.tasks import make_async_request
from api_tokens.models import UserWBToken
from catalog.services import normalized_article_ids, record_stock_snapshots
import aiohttp
import asyncio
from asgiref.sync import sync_to_async

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('leftovers.tasks')

url_orders = 'https://statistics-api.wildberries.ru/api/v1/supplier/orders'
url_supplier_stocks = 'https://statistics-api.wildberries.ru/api/v1/supplier/stocks'
url_wb_warehouses_inventory = 'https://seller-analytics-api.wildberries.ru/api/analytics/v1/stocks-report/wb-warehouses'
WB_WAREHOUSES_REPORT_LIMIT = 250000
WB_WAREHOUSES_REPORT_MAX_PAGES = 5
WB_WAREHOUSES_REPORT_PAGE_DELAY_SECONDS = 20


def _is_demo_jwt(jwt_token):
    return str(jwt_token or '').startswith('demo-wb-token')


def _to_int_list(values, limit=None):
    result = []
    for value in values or []:
        try:
            int_value = int(value)
        except (TypeError, ValueError):
            continue
        if int_value <= 0:
            continue
        result.append(int_value)
        if limit and len(result) >= limit:
            break
    return result


def _item_nm_id(item):
    if not isinstance(item, dict):
        return None
    try:
        return int(item.get('nmId') or item.get('nmID') or 0)
    except (TypeError, ValueError):
        return None


def _demo_stocks_data():
    articles = [
        (1001001, 'GLD-BASIL-01', 'Набор кухонных контейнеров Basil', 1.0),
        (1001002, 'GLD-LEMON-02', 'Органайзер для ванной Lemon', 0.78),
    ]
    warehouses = [
        ('Рязань (Тюшевское)', 118),
        ('Сабурово', 94),
        ('Владимир', 76),
        ('Тула', 61),
        ('Электросталь', 88),
        ('Казань', 72),
        ('Краснодар', 54),
        ('Екатеринбург - Испытателей 14г', 43),
        ('Санкт-Петербург Уткина Заводь', 39),
        ('Новосибирск', 52),
        ('Минск', 31),
    ]
    rows = []
    for nm_id, supplier_article, subject, factor in articles:
        for warehouse_name, base_quantity in warehouses:
            quantity = int(base_quantity * factor)
            rows.append({
                'warehouseName': warehouse_name,
                'supplierArticle': supplier_article,
                'nmId': nm_id,
                'barcode': f'{nm_id}000',
                'quantity': quantity,
                'quantityFull': quantity,
                'category': 'Товары для дома',
                'subject': subject,
                'brand': 'GlaDO Demo',
                'techSize': '0',
            })
    return rows


def _demo_orders_data(date_from_str):
    start_date = datetime.datetime.strptime(date_from_str[:10], '%Y-%m-%d').date()
    articles = [
        (1001001, 'GLD-BASIL-01', 1.0),
        (1001002, 'GLD-LEMON-02', 0.82),
    ]
    regions = [
        'Московская область',
        'Республика Татарстан',
        'Краснодарский край',
        'Свердловская область',
        'Ленинградская область',
        'Новосибирская область',
        'Минская область',
    ]
    rows = []
    for day_index in range(14):
        order_date = start_date + datetime.timedelta(days=day_index)
        for article_index, (nm_id, supplier_article, factor) in enumerate(articles):
            daily_orders = max(3, int((7 + day_index + article_index * 2) * factor))
            for order_index in range(daily_orders):
                rows.append({
                    'nmId': nm_id,
                    'supplierArticle': supplier_article,
                    'regionName': regions[(day_index + order_index + article_index) % len(regions)],
                    'warehouseName': 'Коледино',
                    'date': order_date.isoformat(),
                    'lastChangeDate': f'{order_date.isoformat()}T12:00:00',
                    'isCancel': False,
                })
    return rows

# Асинхронная версия функции получения токена
@sync_to_async
def get_jwt_token_by_cab_num_async(cab_num):
    """
    Асинхронно получает JWT токен по ID токена из базы данных
    """
    try:
        token_obj = UserWBToken.objects.select_related('user').get(id=cab_num, is_active=True)
        return token_obj.wb_api_token
    except UserWBToken.DoesNotExist:
        logger.error(f"Токен с ID {cab_num} не найден или не активен")
        return None

@sync_to_async
def get_leftovers_token_context_async(cab_num):
    try:
        token_obj = UserWBToken.objects.select_related('user').get(id=cab_num, is_active=True)
        return token_obj.wb_api_token, normalized_article_ids(token_obj)
    except UserWBToken.DoesNotExist:
        logger.error(f"Token with ID {cab_num} not found or inactive")
        return None, []


def _extract_task_id(response_data):
    if not isinstance(response_data, dict):
        return None
    data = response_data.get('data') or {}
    return data.get('taskId') or data.get('id') or response_data.get('taskId') or response_data.get('id')

def _extract_task_status(response_data):
    if not isinstance(response_data, dict):
        return None
    data = response_data.get('data') or {}
    return (data.get('status') or response_data.get('status') or '').lower()

def _normalize_warehouse_remains_rows(report_rows):
    """
    Adapts the current warehouse_remains report to the old supplier/stocks row
    shape used by the existing leftovers tables.
    """
    if not isinstance(report_rows, list):
        return []

    normalized = []
    for item in report_rows:
        if not isinstance(item, dict):
            continue

        warehouses = item.get('warehouses')
        if not isinstance(warehouses, list):
            nm_id = item.get('nmId') or item.get('nmID')
            warehouse_name = (
                item.get('warehouseName')
                or item.get('warehouse')
                or item.get('warehouse_name')
                or item.get('officeName')
                or item.get('office')
                or ''
            )
            quantity = (
                item.get('quantity')
                or item.get('quantityFull')
                or item.get('qty')
                or item.get('stock')
                or item.get('stocks')
                or 0
            )
            normalized.append({
                'warehouseName': warehouse_name,
                'supplierArticle': item.get('supplierArticle') or item.get('vendorCode') or '',
                'nmId': nm_id,
                'barcode': item.get('barcode') or '',
                'quantity': quantity,
                'quantityFull': quantity,
                'category': item.get('category') or item.get('subjectName') or item.get('subject') or '',
                'subject': item.get('subject') or item.get('subjectName') or item.get('category') or '',
                'brand': item.get('brand') or '',
                'techSize': item.get('techSize') or item.get('size') or '',
            })
            continue

        nm_id = item.get('nmId') or item.get('nmID')
        supplier_article = item.get('vendorCode') or item.get('supplierArticle') or ''
        subject = item.get('subjectName') or item.get('subject') or ''
        category = item.get('category') or subject
        brand = item.get('brand') or ''
        barcode = item.get('barcode') or ''
        tech_size = item.get('techSize') or ''

        for warehouse in warehouses:
            if not isinstance(warehouse, dict):
                continue
            warehouse_name = warehouse.get('warehouseName') or ''
            quantity = warehouse.get('quantity', 0) or 0
            normalized.append({
                'warehouseName': warehouse_name,
                'supplierArticle': supplier_article,
                'nmId': nm_id,
                'barcode': barcode,
                'quantity': quantity,
                'quantityFull': quantity,
                'category': category,
                'subject': subject,
                'brand': brand,
                'techSize': tech_size,
            })

    return normalized

def _extract_warehouse_report_rows(response_data):
    if isinstance(response_data, dict):
        data = response_data.get('data')
        if isinstance(data, dict):
            return data.get('items') or data.get('report') or []
        if isinstance(data, list):
            return data
        return response_data.get('items') or response_data.get('report') or []
    return response_data or []


async def _load_warehouse_remains_data(headers, cab_num, date_from_str, nm_ids=None):
    """
    Loads the current WB warehouses inventory report and adapts it to the
    historical row shape consumed by the existing leftovers tables.
    """
    if not simulator_url():
        raise ValueError(STOCKS_UNAVAILABLE)
    nm_ids = _to_int_list(nm_ids, limit=1000)
    report_rows = []

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=90)) as session:
        for page in range(WB_WAREHOUSES_REPORT_MAX_PAGES):
            offset = page * WB_WAREHOUSES_REPORT_LIMIT
            payload = {
                'nmIds': nm_ids,
                'chrtIds': [],
                'limit': WB_WAREHOUSES_REPORT_LIMIT,
                'offset': offset,
            }
            logger.info(
                "WB stocks-report/wb-warehouses POST for cabinet %s, offset %s, nmIds %s",
                cab_num,
                offset,
                len(nm_ids),
            )
            response_data = await make_async_request(
                session,
                url_wb_warehouses_inventory,
                method='POST',
                headers=headers,
                data=payload,
                max_retries=3,
            )
            if response_data is None:
                logger.warning(
                    "WB stocks-report/wb-warehouses POST failed for cabinet %s, falling back to supplier/stocks",
                    cab_num,
                )
                return await _load_supplier_stocks_data(headers, cab_num, date_from_str, nm_ids)

            page_rows = _extract_warehouse_report_rows(response_data)
            if not isinstance(page_rows, list):
                logger.warning("WB stocks report response has unexpected shape for cabinet %s, falling back to supplier/stocks", cab_num)
                return await _load_supplier_stocks_data(headers, cab_num, date_from_str, nm_ids)

            report_rows.extend(page_rows)
            if len(page_rows) < WB_WAREHOUSES_REPORT_LIMIT:
                break

            await asyncio.sleep(WB_WAREHOUSES_REPORT_PAGE_DELAY_SECONDS)

    normalized_rows = _normalize_warehouse_remains_rows(report_rows)
    if not normalized_rows:
        logger.warning(
            "WB stocks-report/wb-warehouses returned 0 normalized rows for cabinet %s, falling back to supplier/stocks",
            cab_num,
        )
        return await _load_supplier_stocks_data(headers, cab_num, date_from_str, nm_ids)

    logger.info(f"WB updated stocks report loaded for cabinet {cab_num}: {len(normalized_rows)} normalized rows")
    return normalized_rows


async def _load_supplier_stocks_data(headers, cab_num, date_from_str, nm_ids=None):
    if not simulator_url():
        raise ValueError(STOCKS_UNAVAILABLE)
    nm_ids = set(_to_int_list(nm_ids))
    all_stocks_data = []
    last_change_date = date_from_str
    request_count = 0
    max_requests = 10

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=90)) as session:
        while request_count < max_requests:
            request_count += 1
            params = {"dateFrom": last_change_date}
            logger.info("WB supplier/stocks GET for cabinet %s, request %s, dateFrom %s", cab_num, request_count, last_change_date)
            stocks_batch = await make_async_request(
                session,
                url=url_supplier_stocks,
                method='GET',
                headers=headers,
                params=params,
                max_retries=3,
            )
            if stocks_batch is None:
                logger.warning("WB supplier/stocks failed for cabinet %s on request %s", cab_num, request_count)
                break
            if not isinstance(stocks_batch, list) or not stocks_batch:
                break

            if nm_ids:
                filtered_batch = [
                    item for item in stocks_batch
                    if _item_nm_id(item) in nm_ids
                ]
            else:
                filtered_batch = stocks_batch
            logger.info(
                "WB supplier/stocks batch for cabinet %s: %s raw rows, %s rows after nmIds filter",
                cab_num,
                len(stocks_batch),
                len(filtered_batch),
            )
            all_stocks_data.extend(filtered_batch)

            if len(stocks_batch) < 100000:
                break

            last_record = stocks_batch[-1]
            last_change_date = last_record.get('lastChangeDate', '')
            if not last_change_date:
                break
            await asyncio.sleep(1)

    logger.info("WB supplier/stocks loaded for cabinet %s: %s rows", cab_num, len(all_stocks_data))
    return all_stocks_data
    
@shared_task(bind=True, max_retries=3, default_retry_delay=300)
def get_cluster_stocks_data_async(self, cab_num):
    """
    Асинхронная задача для получения данных об остатках по кластерам
    """
    try:
        # Автоматически рассчитываем даты: с 14 дней назад по вчера
        today = datetime.datetime.now().date()
        date_from = today - datetime.timedelta(days=365)
        date_from_str = date_from.strftime('%Y-%m-%d')
        
        logger.info(f"Асинхронное получение остатков по кластерам для кабинета {cab_num} с {date_from_str}")
        
        stocks_data = asyncio.run(get_stocks_data(cab_num, date_from_str))
        logger.info(f"Успешно получено {len(stocks_data)} записей об остатках для кластеров")
        return stocks_data
        
    except Exception as exc:
        logger.error(f"Ошибка в асинхронной задаче получения остатков по кластерам: {exc}")
        if self.request.retries < self.max_retries:
            raise self.retry(exc=exc)
        return []

@shared_task(bind=True, max_retries=3, default_retry_delay=300)
def get_turnover_data_async(self, cab_num):
    """
    Асинхронная задача для получения данных об оборачиваемости
    """
    try:
        # Автоматически рассчитываем даты: с 14 дней назад по вчера
        today = datetime.datetime.now().date()
        date_from = today - datetime.timedelta(days=14)
        date_from_str = date_from.strftime('%Y-%m-%d')
        
        logger.info(f"Асинхронное получение данных для оборачиваемости кабинета {cab_num}")
        
        # Получаем оба типа данных
        stocks_data = asyncio.run(get_stocks_data(cab_num, date_from_str))
        orders_data = asyncio.run(get_orders_data(cab_num, date_from_str))
        
        logger.info(f"Для оборачиваемости получено: {len(stocks_data)} остатков, {len(orders_data)} заказов")
        
        return {
            'stocks_data': stocks_data,
            'orders_data': orders_data
        }
        
    except Exception as exc:
        logger.error(f"Ошибка в асинхронной задаче получения оборачиваемости: {exc}")
        if self.request.retries < self.max_retries:
            raise self.retry(exc=exc)
        return {'stocks_data': [], 'orders_data': []}

@shared_task(bind=True, max_retries=3, default_retry_delay=300)
def get_stocks_data_async(self, cab_num):
    """
    Асинхронная задача для получения данных об остатках
    """
    try:
        # Автоматически рассчитываем даты: с 14 дней назад по вчера
        today = datetime.datetime.now().date()
        date_from = today - datetime.timedelta(days=365)
        date_from_str = date_from.strftime('%Y-%m-%d')
        
        logger.info(f"Асинхронное получение остатков для кабинета {cab_num} с {date_from_str}")
        
        stocks_data = asyncio.run(get_stocks_data(cab_num, date_from_str))
        logger.info(f"Успешно получено {len(stocks_data)} записей об остатках")
        return stocks_data
        
    except Exception as exc:
        logger.error(f"Ошибка в асинхронной задаче получения остатков: {exc}")
        if self.request.retries < self.max_retries:
            raise self.retry(exc=exc)
        return []

@shared_task(bind=True, max_retries=3, default_retry_delay=300)
def get_orders_data_async(self, cab_num):
    """
    Асинхронная задача для получения данных о заказах
    """
    try:
        # Автоматически рассчитываем даты: с 14 дней назад по вчера
        today = datetime.datetime.now().date()
        date_from = today - datetime.timedelta(days=14)
        date_from_str = date_from.strftime('%Y-%m-%d')
        
        logger.info(f"Асинхронное получение заказов для кабинета {cab_num} с {date_from_str}")
        
        orders_data = asyncio.run(get_orders_data(cab_num, date_from_str))
        logger.info(f"Успешно получено {len(orders_data)} записей о заказах")
        return orders_data
        
    except Exception as exc:
        logger.error(f"Ошибка в асинхронной задаче получения заказов: {exc}")
        if self.request.retries < self.max_retries:
            raise self.retry(exc=exc)
        return []

@shared_task(bind=True, max_retries=3, default_retry_delay=300)
def get_needs_data_async(self, cab_num, min_residual=50, period_multiplier=1):
    """
    Асинхронная задача для получения данных о потребностях (остатки + заказы)
    с поддержкой параметров минимального остатка и периода
    """
    try:
        # Автоматически рассчитываем даты: с 14 дней назад по вчера
        today = datetime.datetime.now().date()
        date_from = today - datetime.timedelta(days=14)
        date_from_str = date_from.strftime('%Y-%m-%d')
        
        logger.info(f"Асинхронное получение данных для потребностей кабинета {cab_num}, мин.остаток: {min_residual}, период: {period_multiplier}")
        
        # Получаем оба типа данных
        stocks_data = asyncio.run(get_stocks_data(cab_num, date_from_str))
        orders_data = asyncio.run(get_orders_data(cab_num, date_from_str))
        
        logger.info(f"Для потребностей получено: {len(stocks_data)} остатков, {len(orders_data)} заказов")
        
        return {
            'stocks_data': stocks_data,
            'orders_data': orders_data,
            'min_residual': min_residual,
            'period_multiplier': period_multiplier
        }
        
    except Exception as exc:
        logger.error(f"Ошибка в асинхронной задаче получения потребностей: {exc}")
        if self.request.retries < self.max_retries:
            raise self.retry(exc=exc)
        return {'stocks_data': [], 'orders_data': [], 'min_residual': min_residual, 'period_multiplier': period_multiplier}

async def get_stocks_data(cab_num, date_from_str):
    """
    Асинхронная версия получения остатков
    """
    try:
        logger.info(f"Получение остатков для кабинета {cab_num}")
        
        # Получаем JWT токен из базы данных асинхронно
        jwt_token, nm_ids = await get_leftovers_token_context_async(cab_num)
        if not jwt_token:
            logger.error(f"Не удалось получить JWT токен для кабинета {cab_num}")
            return []

        if _is_demo_jwt(jwt_token):
            logger.info(f"Возвращаем demo-остатки для кабинета {cab_num}")
            return _demo_stocks_data()
        
        headers = {'Authorization': jwt_token}
        rows = await _load_warehouse_remains_data(headers, cab_num, date_from_str, nm_ids)
        try:
            await capture_loaded_stock_snapshots(cab_num, rows)
        except Exception:
            logger.exception("Could not persist stock snapshots for cabinet %s", cab_num)
        return rows
        
    except Exception as exc:
        logger.error(f"Ошибка при получении остатков: {exc}")
        return []

@sync_to_async
def capture_loaded_stock_snapshots(cab_num, rows):
    token = UserWBToken.objects.get(pk=cab_num)
    return record_stock_snapshots(token, rows)


async def get_orders_data(cab_num, date_from_str):
    """
    Асинхронная функция для получения данных о заказах
    """
    try:
        logger.info(f"Получение заказов для кабинета {cab_num}")

        # Получаем JWT токен из базы данных асинхронно
        jwt_token = await get_jwt_token_by_cab_num_async(cab_num)
        if not jwt_token:
            logger.error(f"Не удалось получить JWT токен для кабинета {cab_num}")
            return []

        if _is_demo_jwt(jwt_token):
            logger.info(f"Возвращаем demo-заказы для кабинета {cab_num}")
            return _demo_orders_data(date_from_str)
        
        headers = {'Authorization': jwt_token}
        
        all_orders_data = []
        last_change_date = date_from_str
        request_count = 0
        max_requests = 10
        
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session:
            while request_count < max_requests:
                request_count += 1
                
                params = {
                    "dateFrom": last_change_date,
                }
                
                logger.info(f"Запрос заказов {request_count} с dateFrom: {last_change_date}")
                
                # Получаем данные напрямую, без проверки status_code
                orders_batch = await make_async_request(
                    session,
                    url=url_orders,
                    method='GET',
                    headers=headers,
                    params=params,
                    max_retries=10
                )
                
                # make_async_request возвращает данные напрямую или None при ошибке
                if orders_batch is None:
                    logger.warning(f"Ошибка при получении заказов (запрос {request_count})")
                    break
                
                if not orders_batch or not isinstance(orders_batch, list):
                    logger.info("Получен пустой ответ или все данные выгружены")
                    break
                
                if len(orders_batch) == 0:
                    logger.info("Получен пустой массив - все заказы выгружены")
                    break
                
                logger.info(f"Получено {len(orders_batch)} записей о заказах в батче {request_count}")
                all_orders_data.extend(orders_batch)
                
                # Если получено меньше записей, значит это последний батч
                if len(orders_batch) < 50000:
                    logger.info(f"Получен последний батч ({len(orders_batch)} записей)")
                    break
                
                # Получаем последнюю дату изменения для следующего запроса
                last_record = orders_batch[-1]
                last_change_date = last_record.get('lastChangeDate', '')
                
                if not last_change_date:
                    logger.warning("Не удалось получить lastChangeDate из последней записи")
                    break
                
                logger.info(f"Следующий запрос с lastChangeDate: {last_change_date}")
                
                # Задержка между запросами
                await asyncio.sleep(1)
        
        logger.info(f"Всего получено {len(all_orders_data)} записей о заказах для кабинета {cab_num}")
        return all_orders_data
        
    except Exception as exc:
        logger.error(f"Ошибка при получении заказов: {exc}")
        return []
