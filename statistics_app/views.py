from django.shortcuts import render, redirect
from .forms import StatisticsForm, RabochkaForm
from .metric_formulas import derive_metrics
from .models import Statics, User
from collections import defaultdict
import logging
from datetime import timedelta, datetime
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from common.decorators import subscription_required
from django.core.cache import cache
import hashlib
import uuid
import json

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('statistics_app.views')


@login_required
@subscription_required
def statistics_list_view(request):
    # Получаем пользователя через proxy-модель
    try:
        user = User.objects.get(id=request.user.id)
    except User.DoesNotExist:
        messages.error(request, 'Пользователь не найден.')
        return redirect('accounts:login')
    
    context = {}
    form = StatisticsForm(request.POST or None, user=user)
    context['form'] = form

    if request.method == 'POST' and form.is_valid():
        choice_type = form.get_choice_type()
        article_number = form.cleaned_data.get('article', '').strip()
        token = form.cleaned_data.get('token')
        date_start = form.cleaned_data.get('date_start')
        date_end = form.cleaned_data.get('date_end')
        date_start_2 = form.cleaned_data.get('date_start_2')
        date_end_2 = form.cleaned_data.get('date_end_2')

        date_start_str = date_start.strftime('%Y-%m-%d')
        date_end_str = date_end.strftime('%Y-%m-%d')

        # Базовый запрос с фильтрами по пользователю и дате
        base_query = Statics.objects.select_related('token').filter(
            user=user, 
            date__range=(date_start_str, date_end_str)
        )

        # В зависимости от выбранного типа формируем запрос
        if choice_type == 'article' and article_number:
            # Поиск по конкретному артикулу
            data_range_1 = base_query.filter(article_number_WB=article_number)
            if not data_range_1.exists():
                context['error'] = f'Данные для артикула {article_number} за указанный период не найдены'
            else:
                product_name = data_range_1.first().product_name
                context['product_name'] = product_name
                context['article_number'] = article_number
                context['total_interval'] = f"{date_start.strftime('%d.%m.%Y')} - {date_end.strftime('%d.%m.%Y')}"
                context['choice_type'] = 'article'

                stats_data = prepare_statistics_data(data_range_1, date_start, date_end)
                context['stats_data'] = stats_data

        elif choice_type == 'token' and token:
            # Поиск по токену (все артикулы этого токена)
            data_range_1 = base_query.filter(token=token)
            if not data_range_1.exists():
                context['error'] = f'Данные для токена {token.token_name} за указанный период не найдены'
            else:
                # Получаем все уникальные артикулы для этого токена
                articles = data_range_1.values_list('article_number_WB', flat=True).distinct()
                context['token_name'] = token.token_name
                context['articles_count'] = len(articles)
                context['total_interval'] = f"{date_start.strftime('%d.%m.%Y')} - {date_end.strftime('%d.%m.%Y')}"
                context['choice_type'] = 'token'

                stats_data = prepare_statistics_data(data_range_1, date_start, date_end)
                context['stats_data'] = stats_data

        # Обработка второго периода для сравнения
        if date_start_2 and date_end_2 and 'error' not in context:
            date_start_str_2 = date_start_2.strftime('%Y-%m-%d')
            date_end_str_2 = date_end_2.strftime('%Y-%m-%d')
            
            base_query_2 = Statics.objects.select_related('token').filter(
                user=user, 
                date__range=(date_start_str_2, date_end_str_2)
            )
            
            if choice_type == 'article' and article_number:
                data_range_2 = base_query_2.filter(article_number_WB=article_number)
            elif choice_type == 'token' and token:
                data_range_2 = base_query_2.filter(token=token)
            else:
                data_range_2 = Statics.objects.none()
            
            if data_range_2.exists():
                stats_data_2 = prepare_statistics_data(data_range_2, date_start_2, date_end_2)
                context['stats_data_2'] = stats_data_2
                context['comparison_interval'] = f"{date_start_2.strftime('%d.%m.%Y')} - {date_end_2.strftime('%d.%m.%Y')}"
    
    return render(request, 'statistics_app/statistics_list.html', context)


@login_required
@subscription_required
def rabochka_list_view(request):
    # Получаем пользователя через proxy-модель
    try:
        user = User.objects.get(id=request.user.id)
    except User.DoesNotExist:
        messages.error(request, 'Пользователь не найден.')
        return redirect('accounts:login')
    
    context = {}
    form = RabochkaForm(request.POST or None)
    context['form'] = form

    # Определяем параметры для загрузки данных
    article_numbers = []
    date_start = None
    date_end = None
    load_data = False

    # Обработка комментариев - сохраняем параметры из скрытых полей
    if request.method == 'POST' and ('add_comment' in request.POST or 'delete_comment' in request.POST):
        comment_article = request.POST.get('article_number')
        comment_date = request.POST.get('comment_date')
        preserved_date_start = request.POST.get('preserved_date_start')
        preserved_date_end = request.POST.get('preserved_date_end')
        comment_text = request.POST.get('comment_text')

        logger.info(f"DEBUG: comment_article={comment_article}, comment_date={comment_date}")
        logger.info(f"DEBUG: preserved_date_start={preserved_date_start}, preserved_date_end={preserved_date_end}")
        
        if comment_article and comment_date:
            try:
                stat_entry = Statics.objects.select_related('token').get(
                    user=user,
                    article_number_WB=comment_article,
                    date=comment_date
                )
                
                if 'add_comment' in request.POST:
                    stat_entry.comments = comment_text
                    stat_entry.save()
                    context['comment_success'] = 'Комментарий успешно сохранен'
                elif 'delete_comment' in request.POST:
                    stat_entry.comments = None
                    stat_entry.save()
                    context['comment_success'] = 'Комментарий удален'

                invalidate_user_stats_cache(user.id) # Удаляем все кеши пользователя
                
            except Statics.DoesNotExist:
                context['comment_error'] = 'Запись для комментария не найдена'

        if comment_article:
            article_numbers = [comment_article]
            
            if preserved_date_start and preserved_date_end:
                try:
                    date_start = datetime.strptime(preserved_date_start, '%Y-%m-%d').date()
                    date_end = datetime.strptime(preserved_date_end, '%Y-%m-%d').date()
                    load_data = True
                except (ValueError, TypeError):
                    pass
            elif form.data.get('date_start') and form.data.get('date_end'):
                try:
                    date_start = datetime.strptime(form.data.get('date_start'), '%Y-%m-%d').date()
                    date_end = datetime.strptime(form.data.get('date_end'), '%Y-%m-%d').date()
                    load_data = True
                except (ValueError, TypeError):
                    pass

    elif request.method == 'POST' and form.is_valid():
        article_input = form.cleaned_data.get('article', '').strip()
        # Разделяем артикулы по запятой и очищаем от пробелов
        article_numbers = [art.strip() for art in article_input.split(',') if art.strip()]
        date_start = form.cleaned_data.get('date_start')
        date_end = form.cleaned_data.get('date_end')
        load_data = True

    if load_data and article_numbers and date_start and date_end:
        date_start_str = date_start.strftime('%Y-%m-%d')
        date_end_str = date_end.strftime('%Y-%m-%d')

        # Получаем данные для всех артикулов
        data_range = Statics.objects.select_related('token').filter(
            user=user, 
            article_number_WB__in=article_numbers, 
            date__range=(date_start_str, date_end_str)
        ).order_by('-date')
        
        if not data_range.exists():
            context['error'] = f'Данные для артикулов {", ".join(article_numbers)} за указанный период не найдены'
        else:
            # Получаем информацию о товарах
            product_names = []
            img_urls = []
            for article in article_numbers:
                article_data = data_range.filter(article_number_WB=article).first()
                if article_data and article_data.product_name and article_data.img_url:
                    product_names.append(article_data.product_name)
                    img_urls.append(article_data.img_url)
            
            context['img_url'] = img_urls
            context['product_names'] = product_names
            context['article_numbers'] = article_numbers
            context['total_interval'] = f"{date_start.strftime('%d.%m.%Y')} - {date_end.strftime('%d.%m.%Y')}"

            stats_data = prepare_statistics_data(data_range, date_start, date_end)
            context['stats_data'] = stats_data
            
            form.initial = {
                'article': ', '.join(article_numbers),
                'date_start': date_start,
                'date_end': date_end
            }

    return render(request, 'statistics_app/rabochka_list.html', context)

def make_stats_cache_key(user_id, queryset, date_start, date_end):
    """
    Формируем стабильный ключ кеша не из сыроого SQL, а из логических параметров:
    - id пользователя
    - список артикулов
    - список токенов
    - диапазон дат
    """
    # Список артикулов из выборки
    article_numbers = list(
        queryset.values_list('article_number_WB', flat=True).distinct()
    )
    article_numbers = [a for a in article_numbers if a]  # убираем пустые
    article_numbers.sort()

    # Список токенов из выборки
    token_ids = list(
        queryset.values_list('token_id', flat=True).distinct()
    )
    token_ids = [t for t in token_ids if t is not None]
    token_ids.sort()
    owner_ids = set(queryset.values_list('user_id', flat=True))

    payload = {
        "user_id": user_id,
        "articles": article_numbers,
        "tokens": token_ids,
        "date_start": date_start.isoformat(),
        "date_end": date_end.isoformat(),
        "owner_generations": {str(owner): cache.get_or_set(f"stats_generation_u{owner}",
                                                          lambda: uuid.uuid4().hex, timeout=None)
                              for owner in sorted(owner_ids)},
    }

    # Каноническая строка параметров → хеш
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    key_hash = hashlib.md5(raw.encode()).hexdigest()[:16]

    # Сам ключ
    return f"stats_u{user_id}_v5_{key_hash}"


def prepare_statistics_data(queryset, date_start, date_end):
    """Подготовка данных статистики для отображения без агрегации"""
    try:
        user_id = queryset.first().user_id
    except AttributeError:
        # Если queryset пустой
        user_id = "unknown"
    
    data_count = queryset.count()

    if data_count > 10000:  # Слишком много данных - уменьшаем таймаут
        cache_timeout = 600  # 10 минут
    else:
        cache_timeout = 3600  # 1 час

    # Создаем хеш запроса
    cache_key = make_stats_cache_key(user_id, queryset, date_start, date_end)
    
    cached_result = cache.get(cache_key)
    
    if cached_result:
        logger.info(f"Cache HIT: {cache_key}, records: {queryset.count()}")
        # Восстанавливаем defaultdict из кешированных данных
        return restore_defaultdicts_from_cache(cached_result)
    else:
        logger.info(f"Cache MISS: {cache_key}, calculating...")
    
    stats_data = {
        'dates': [],
        'daily_stats': defaultdict(dict),
        'dates_data': {},
        'totals': {
            'all': defaultdict(int),
            'search': defaultdict(int),
            'rack': defaultdict(int)
        },
        'articles_data': defaultdict(lambda: defaultdict(dict))
    }
    
    # Собираем все даты в диапазоне
    current_date = date_start
    while current_date <= date_end:
        date_str = current_date.strftime('%Y-%m-%d')
        stats_data['dates'].append(date_str)
        stats_data['dates_data'][date_str] = {
            'day_name': get_russian_day_name(current_date)
        }
        current_date += timedelta(days=1)
    
    # Собираем данные без агрегации - для каждой пары артикул-дата
    for stat in queryset:
        date_str = stat.date.strftime('%Y-%m-%d')
        article_number = stat.article_number_WB
        
        # Сохраняем данные для конкретного артикула и даты
        all_metrics = calculate_detailed_metrics(stat, 'all')
        search_metrics = calculate_detailed_metrics(stat, 'search')
        rack_metrics = calculate_detailed_metrics(stat, 'rack')
        
        # Сохраняем в новую структуру
        stats_data['articles_data'][article_number][date_str]['all'] = all_metrics
        stats_data['articles_data'][article_number][date_str]['search'] = search_metrics
        stats_data['articles_data'][article_number][date_str]['rack'] = rack_metrics
        
        # Также сохраняем в старую структуру для обратной совместимости
        stats_data['daily_stats'][date_str][article_number] = {
            'all': all_metrics,
            'search': search_metrics,
            'rack': rack_metrics
        }
        
        # Суммируем только базовые показатели для итогов
        for metric_type, metrics in [('all', all_metrics), ('search', search_metrics), ('rack', rack_metrics)]:
            # Суммируем только абсолютные значения, не процентные
            _add_nullable_metric(stats_data['totals'][metric_type], 'ad_views', metrics.get('ad_views'))
            _add_nullable_metric(stats_data['totals'][metric_type], 'ad_clicks', metrics.get('ad_clicks'))
            _add_nullable_metric(stats_data['totals'][metric_type], 'ad_basket', metrics.get('ad_basket'))
            _add_nullable_metric(stats_data['totals'][metric_type], 'ad_orders_count', metrics.get('ad_orders_count'))
            _add_nullable_metric(stats_data['totals'][metric_type], 'ad_orders_sum', metrics.get('ad_orders_sum'))
            _add_nullable_metric(stats_data['totals'][metric_type], 'ad_cost', metrics.get('ad_cost'))
            _add_nullable_metric(stats_data['totals'][metric_type], 'views', metrics.get('views'))
            _add_nullable_metric(stats_data['totals'][metric_type], 'clicks', metrics.get('clicks'))
            _add_nullable_metric(stats_data['totals'][metric_type], 'basket', metrics.get('basket'))
            _add_nullable_metric(stats_data['totals'][metric_type], 'orders_count', metrics.get('orders_count'))
            _add_nullable_metric(stats_data['totals'][metric_type], 'orders_sum', metrics.get('orders_sum'))
            _add_nullable_metric(stats_data['totals'][metric_type], 'buyouts_count', metrics.get('buyouts_count'))
            _add_nullable_metric(stats_data['totals'][metric_type], 'buyouts_sum', metrics.get('buyouts_sum'))
            _add_nullable_metric(stats_data['totals'][metric_type], 'organic_orders_count', metrics.get('organic_orders_count', 0))
            _add_nullable_metric(stats_data['totals'][metric_type], 'organic_orders_sum', metrics.get('organic_orders_sum', 0))
    
    # Пересчитываем процентные показатели для итогов на основе суммарных значений
    for metric_type in ['all', 'search', 'rack']:
        derive_metrics(stats_data['totals'][metric_type])

    # Пересчитываем итоги для каждого артикула отдельно
    for article_number in stats_data['articles_data']:
        article_totals = {
            'all': defaultdict(int),
            'search': defaultdict(int),
            'rack': defaultdict(int)
        }
        
        # Сначала суммируем только абсолютные значения
        for date_str in stats_data['dates']:
            daily_data = stats_data['articles_data'][article_number].get(date_str, {})
            if not daily_data:
                continue  # An absent day is a gap, never an observed zero.
            for metric_type in ['all', 'search', 'rack']:
                metrics = daily_data.get(metric_type, {})
                # Суммируем только базовые показатели, не процентные
                _add_nullable_metric(article_totals[metric_type], 'ad_views', metrics.get('ad_views'))
                _add_nullable_metric(article_totals[metric_type], 'ad_clicks', metrics.get('ad_clicks'))
                _add_nullable_metric(article_totals[metric_type], 'ad_basket', metrics.get('ad_basket'))
                _add_nullable_metric(article_totals[metric_type], 'ad_orders_count', metrics.get('ad_orders_count'))
                _add_nullable_metric(article_totals[metric_type], 'ad_orders_sum', metrics.get('ad_orders_sum'))
                _add_nullable_metric(article_totals[metric_type], 'ad_cost', metrics.get('ad_cost'))
                _add_nullable_metric(article_totals[metric_type], 'views', metrics.get('views'))
                _add_nullable_metric(article_totals[metric_type], 'clicks', metrics.get('clicks'))
                _add_nullable_metric(article_totals[metric_type], 'basket', metrics.get('basket'))
                _add_nullable_metric(article_totals[metric_type], 'orders_count', metrics.get('orders_count'))
                _add_nullable_metric(article_totals[metric_type], 'orders_sum', metrics.get('orders_sum'))
                _add_nullable_metric(article_totals[metric_type], 'buyouts_count', metrics.get('buyouts_count'))
                _add_nullable_metric(article_totals[metric_type], 'buyouts_sum', metrics.get('buyouts_sum'))
        
        # Теперь пересчитываем процентные показатели на основе суммарных значений
        for metric_type in ['all', 'search', 'rack']:
            derive_metrics(article_totals[metric_type])
        
        # Сохраняем итоги для артикула
        stats_data['articles_data'][article_number]['totals'] = article_totals

    for aggregate in [stats_data['totals'], *(item['totals'] for item in stats_data['articles_data'].values())]:
        for key in ('views', 'clicks', 'basket', 'orders_count', 'orders_sum', 'avg_order_price', 'ctr', 'cr1', 'cr2'):
            aggregate['all']['organic_' + key] = None
    stats_data['data_quality'] = {
        'total_impressions': 'unavailable',
        'organic_attribution': 'unavailable',
        'advertising_spend_sources': sorted({getattr(row, 'ad_spend_source', 'legacy_unverified') for row in queryset}),
        'explanation': 'WB передаёт открытия карточки и рекламные события. Общие показы, отдельная органическая атрибуция и суммы заказов по размещениям не подтверждены. При нулевой базе отношение не определено.',
        'missing_dates_by_article': {
            article: [day for day in stats_data['dates'] if day not in values]
            for article, values in stats_data['articles_data'].items()
        },
    }
    stats_data['data_quality']['period_complete'] = not any(stats_data['data_quality']['missing_dates_by_article'].values())
    if not stats_data['data_quality']['period_complete']:
        stats_data['data_quality']['explanation'] += ' В периоде есть дни без наблюдений: итоги относятся только к полученным строкам.'
    if 'legacy_unverified' in stats_data['data_quality']['advertising_spend_sources']:
        stats_data['data_quality']['explanation'] += ' Старые рекламные расходы могли распределяться по показам; источник и ранее потерянные копейки требуют повторной сверки.'
    cache_data = convert_to_cache_format(stats_data)
    cache.set(cache_key, cache_data, timeout=cache_timeout)
    logger.info(f"Cache SET: {cache_key}, size: {len(str(cache_data))} chars")
    
    return stats_data

def _add_nullable_metric(target, field, value):
    if value is None or target[field] is None:
        target[field] = None
    else:
        target[field] += value


def calculate_detailed_metrics(stat, metric_type):
    from .metric_formulas import detailed_metrics
    return detailed_metrics(stat, metric_type)

def get_russian_day_name(date_obj):
    """Получение русского названия дня недели"""
    days = {
        'Monday': 'Понедельник',
        'Tuesday': 'Вторник',
        'Wednesday': 'Среда',
        'Thursday': 'Четверг',
        'Friday': 'Пятница',
        'Saturday': 'Суббота',
        'Sunday': 'Воскресенье'
    }
    english_day = date_obj.strftime('%A')
    return days.get(english_day, english_day)

def invalidate_user_stats_cache(user_id):
    """Удаляет все кеши статистики для пользователя"""
    # A generation also invalidates cached aggregates containing this owner's
    # rows, and works on backends without pattern deletion (e.g. LocMemCache).
    # In-flight readers may finish an old key; that key is never read again.
    cache.set(f"stats_generation_u{user_id}", uuid.uuid4().hex, timeout=None)
    delete_pattern = getattr(cache, "delete_pattern", None)
    if not callable(delete_pattern):
        return 0
    deleted = delete_pattern(f"*stats_u{user_id}_*")
    logger.info("Deleted %s cache keys for user %s", deleted, user_id)
    return deleted

def restore_defaultdicts_from_cache(cached_data):
    """Восстанавливает defaultdict структуры из кешированных данных"""
    cached_data['daily_stats'] = defaultdict(dict, cached_data['daily_stats'])
    articles_data = cached_data.get('articles_data', {})
    cached_data['articles_data'] = defaultdict(lambda: defaultdict(dict))
    for article, dates in articles_data.items():
        cached_data['articles_data'][article] = defaultdict(dict, dates)
    return cached_data

def convert_to_cache_format(stats_data):
    """Конвертирует данные в формат для кеширования"""
    return {
        'dates': stats_data['dates'],
        'daily_stats': dict(stats_data['daily_stats']),
        'dates_data': stats_data['dates_data'],
        'totals': stats_data['totals'],
        'articles_data': {k: dict(v) for k, v in stats_data['articles_data'].items()},
        'data_quality': stats_data.get('data_quality', {}),
    }
