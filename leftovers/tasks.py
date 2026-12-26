import datetime
from celery import shared_task
from common.wb_transport import wb_access
from .warehouse import ReportError, ReportPending, load_report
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

@sync_to_async
def get_leftovers_token_context_async(cab_num):
    try:
        token_obj = UserWBToken.objects.select_related('user').get(id=cab_num, is_active=True)
        return token_obj.wb_api_token, normalized_article_ids(token_obj)
    except UserWBToken.DoesNotExist:
        logger.error(f"Token with ID {cab_num} not found or inactive")
        return None, []


@sync_to_async
def get_stocks_data(cab_num, date_from_str):
    # The WB warehouse report is a current snapshot, not a time series.
    try:
        token = UserWBToken.objects.select_related("user").get(pk=cab_num, is_active=True)
    except UserWBToken.DoesNotExist:
        raise ReportError("Кабинет отключён или недоступен.") from None
    if _is_demo_jwt(token.wb_api_token):
        return _demo_stocks_data()

    def capture(rows, received):
        try:
            record_stock_snapshots(token, rows, captured_at=received)
        except Exception:
            logger.exception("Could not persist stock snapshots for cabinet %s", cab_num)

    return load_report(token.wb_api_token, cab_num, normalized_article_ids(token), on_download=capture)


def _stock_report(task, cab_num, *, orders=False):
    start = (datetime.date.today() - datetime.timedelta(days=14)).isoformat()
    try:
        stocks = asyncio.run(get_stocks_data(cab_num, start))
    except ReportPending as pending:
        if task.request.retries >= 9:
            raise ReportError("Отчёт WB ещё не готов. Повторите запрос позже.") from None
        raise task.retry(countdown=pending.args[0], max_retries=9)
    if not orders:
        return stocks
    from .views import unmapped_stock
    if unmapped_stock(stocks):
        raise ReportError("WB объединил часть складов. Для регионального расчёта не хватает разбивки. "
                          "Откройте «Остатки по складам» или укажите запас в плане закупки.")
    order_rows = asyncio.run(get_orders_data(cab_num, start))
    if {str(row.get("nmId")) for row in order_rows} - {str(row["nmId"]) for row in stocks}:
        raise ReportError("Нет остатков по части заказанных товаров. Сверьте складской отчёт.")
    return {"stocks_data": stocks, "orders_data": order_rows}


@shared_task(bind=True)
def get_cluster_stocks_data_async(self, cab_num):
    return _stock_report(self, cab_num)


@shared_task(bind=True)
def get_turnover_data_async(self, cab_num):
    return _stock_report(self, cab_num, orders=True)


@shared_task(bind=True)
def get_stocks_data_async(self, cab_num):
    return _stock_report(self, cab_num)


@shared_task(bind=True)
def get_orders_data_async(self, cab_num):
    start = (datetime.date.today() - datetime.timedelta(days=14)).isoformat()
    return asyncio.run(get_orders_data(cab_num, start))


@shared_task(bind=True)
def get_needs_data_async(self, cab_num, min_residual=50, period_multiplier=1):
    return {**_stock_report(self, cab_num, orders=True),
            "min_residual": min_residual, "period_multiplier": period_multiplier}


async def get_orders_data(cab_num, date_from_str):
    """
    Асинхронная функция для получения данных о заказах
    """
    try:
        logger.info(f"Получение заказов для кабинета {cab_num}")

        # Получаем JWT токен из базы данных асинхронно
        jwt_token, nm_ids = await get_leftovers_token_context_async(cab_num)
        if not jwt_token:
            logger.error(f"Не удалось получить JWT токен для кабинета {cab_num}")
            raise ReportError("Кабинет недоступен.")

        if _is_demo_jwt(jwt_token):
            logger.info(f"Возвращаем demo-заказы для кабинета {cab_num}")
            return _demo_orders_data(date_from_str)
        
        if not wb_access():
            raise ReportError("Чтение WB отключено.")
        allowed = set(map(str, nm_ids))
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
                    max_retries=1
                )
                
                if not isinstance(orders_batch, list):
                    raise ReportError("WB не вернул заказы. Проверьте права и лимит категории «Статистика».")
                all_orders_data.extend(row for row in orders_batch if str(row.get("nmId")) in allowed)
                if len(orders_batch) < 50000:
                    return all_orders_data
                last_change_date = orders_batch[-1].get("lastChangeDate")
                if not last_change_date:
                    break
                await asyncio.sleep(1)
        raise ReportError("Выгрузка заказов неполная. Повторите запрос позже.")
    except ReportError:
        raise
    except Exception:
        logger.exception("Failed to load orders for cabinet %s", cab_num)
        raise ReportError("Не удалось получить заказы WB. Попробуйте позже.") from None
