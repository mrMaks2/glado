import datetime
from celery import shared_task
import logging
from statistics_app.tasks import make_async_request
from api_tokens.models import UserWBToken
import aiohttp
import asyncio
from asgiref.sync import sync_to_async

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('leftovers.tasks')

url_orders = 'https://statistics-api.wildberries.ru/api/v1/supplier/orders'
url_wb_warehouses_inventory = 'https://seller-analytics-api.wildberries.ru/api/analytics/v1/stocks-report/wb-warehouses'


def _is_demo_jwt(jwt_token):
    return str(jwt_token or '').startswith('demo-wb-token')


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

async def _load_warehouse_remains_data(headers, cab_num, date_from_str):
    """
    Loads the current WB warehouses inventory report and adapts it to the
    historical row shape consumed by the existing leftovers tables.
    """
    params = {
        'locale': 'ru',
    }

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=90)) as session:
        logger.info(f"WB updated stocks-report/wb-warehouses request for cabinet {cab_num}")
        response_data = await make_async_request(
            session,
            url_wb_warehouses_inventory,
            method='GET',
            headers=headers,
            params=params,
            max_retries=5,
        )

    if isinstance(response_data, dict):
        report_rows = (
            response_data.get('data', {}).get('items')
            if isinstance(response_data.get('data'), dict)
            else response_data.get('data')
        )
        if report_rows is None:
            report_rows = response_data.get('items') or response_data.get('report') or []
    else:
        report_rows = response_data or []

    normalized_rows = _normalize_warehouse_remains_rows(report_rows)
    logger.info(f"WB updated stocks report loaded for cabinet {cab_num}: {len(normalized_rows)} normalized rows")
    return normalized_rows
    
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
        jwt_token = await get_jwt_token_by_cab_num_async(cab_num)
        if not jwt_token:
            logger.error(f"Не удалось получить JWT токен для кабинета {cab_num}")
            return []

        if _is_demo_jwt(jwt_token):
            logger.info(f"Возвращаем demo-остатки для кабинета {cab_num}")
            return _demo_stocks_data()
        
        headers = {'Authorization': jwt_token}
        return await _load_warehouse_remains_data(headers, cab_num, date_from_str)
        
    except Exception as exc:
        logger.error(f"Ошибка при получении остатков: {exc}")
        return []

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
