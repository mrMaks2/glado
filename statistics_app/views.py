from django.shortcuts import render, redirect
from .forms import StatisticsForm, RabochkaForm
from .models import Statics, User
from collections import defaultdict
import logging
from datetime import timedelta, datetime
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from common.decorators import subscription_required
from django.core.cache import cache
import hashlib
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

    payload = {
        "user_id": user_id,
        "articles": article_numbers,
        "tokens": token_ids,
        "date_start": date_start.isoformat(),
        "date_end": date_end.isoformat(),
    }

    # Каноническая строка параметров → хеш
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    key_hash = hashlib.md5(raw.encode()).hexdigest()[:16]

    # Сам ключ
    return f"stats_u{user_id}_v3_{key_hash}"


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
            'all': defaultdict(float),
            'search': defaultdict(float),
            'rack': defaultdict(float)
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
            stats_data['totals'][metric_type]['ad_views'] += metrics.get('ad_views', 0)
            stats_data['totals'][metric_type]['ad_clicks'] += metrics.get('ad_clicks', 0)
            stats_data['totals'][metric_type]['ad_basket'] += metrics.get('ad_basket', 0)
            stats_data['totals'][metric_type]['ad_orders_count'] += metrics.get('ad_orders_count', 0)
            stats_data['totals'][metric_type]['ad_orders_sum'] += metrics.get('ad_orders_sum', 0)
            stats_data['totals'][metric_type]['ad_cost'] += metrics.get('ad_cost', 0)
            _add_nullable_metric(stats_data['totals'][metric_type], 'views', metrics.get('views', 0))
            stats_data['totals'][metric_type]['clicks'] += metrics.get('clicks', 0)
            stats_data['totals'][metric_type]['basket'] += metrics.get('basket', 0)
            stats_data['totals'][metric_type]['orders_count'] += metrics.get('orders_count', 0)
            stats_data['totals'][metric_type]['orders_sum'] += metrics.get('orders_sum', 0)
            stats_data['totals'][metric_type]['buyouts_count'] += metrics.get('buyouts_count', 0)
            _add_nullable_metric(stats_data['totals'][metric_type], 'buyouts_sum', metrics.get('buyouts_sum', 0))
            _add_nullable_metric(stats_data['totals'][metric_type], 'organic_orders_count', metrics.get('organic_orders_count', 0))
            _add_nullable_metric(stats_data['totals'][metric_type], 'organic_orders_sum', metrics.get('organic_orders_sum', 0))
    
    # Пересчитываем процентные показатели для итогов на основе суммарных значений
    for metric_type in ['all', 'search', 'rack']:
        total = stats_data['totals'][metric_type]
        
        # CTR = клики / показы * 100
        if total['ad_views'] > 0:
            total['ad_ctr'] = round((total['ad_clicks'] / total['ad_views']) * 100, 2)
        else:
            total['ad_ctr'] = 0

        if (total['views'] or 0) > 0:
            total['ctr'] = round((total['clicks'] / total['views']) * 100, 2)
        else:
            total['ctr'] = None if total['views'] is None else 0
        
        # CR1 по РК = корзины РК / клики РК * 100
        if total['ad_clicks'] > 0:
            total['ad_cr1'] = round((total['ad_basket'] / total['ad_clicks']) * 100, 2)
        else:
            total['ad_cr1'] = 0
        
        # CR2 по РК = заказы РК / корзины РК * 100
        if total['ad_basket'] > 0:
            total['ad_cr2'] = round((total['ad_orders_count'] / total['ad_basket']) * 100, 2)
        else:
            total['ad_cr2'] = 0
        
        # CR1 по воронке = общие корзины / общие клики * 100
        if total['clicks'] > 0:
            total['cr1'] = round((total['basket'] / total['clicks']) * 100, 2)
        else:
            total['cr1'] = 0
        
        # CR2 по воронке = общие заказы / общие корзины * 100
        if total['basket'] > 0:
            total['cr2'] = round((total['orders_count'] / total['basket']) * 100, 2)
        else:
            total['cr2'] = 0
        
        # CV = заказы / показы * 100
        if (total['views'] or 0) > 0:
            total['cv'] = round((total['orders_count'] / total['views']) * 100, 2)
        else:
            total['cv'] = None if total['views'] is None else 0
        
        # CPC = затраты / клики
        if total['ad_clicks'] > 0:
            total['cpc'] = round(total['ad_cost'] / total['ad_clicks'], 2)
        else:
            total['cpc'] = 0
        
        # CPO = затраты / заказы
        if total['ad_orders_count'] > 0:
            total['cpo'] = round(total['ad_cost'] / total['ad_orders_count'], 2)
        else:
            total['cpo'] = 0
        
        # CPM = затраты / показы * 1000
        if total['ad_views'] > 0:
            total['cpm'] = round((total['ad_cost'] / total['ad_views']) * 1000, 2)
        else:
            total['cpm'] = 0
        
        # ДРР от заказов по РК = затраты / сумма заказов РК * 100
        if total['ad_orders_sum'] > 0:
            total['drr_ad_orders'] = round((total['ad_cost'] / total['ad_orders_sum']) * 100, 2)
        else:
            total['drr_ad_orders'] = 0
        
        # ДРР от общих заказов = затраты / сумма заказов * 100
        if total['orders_sum'] > 0:
            total['drr_orders'] = round((total['ad_cost'] / total['orders_sum']) * 100, 2)
        else:
            total['drr_orders'] = 0
        
        # ДРР от выкупов = затраты / сумма выкупов * 100
        if total['buyouts_sum'] is not None and total['buyouts_sum'] > 0:
            total['drr_buyouts'] = round((total['ad_cost'] / total['buyouts_sum']) * 100, 2)
        else:
            total['drr_buyouts'] = None if total['buyouts_sum'] is None else 0
        
        # Средняя цена заказа = общая сумма заказов / количество заказов
        if total['orders_count'] > 0:
            total['avg_order_price'] = round(total['orders_sum'] / total['orders_count'], 2)
        else:
            total['avg_order_price'] = 0
        
        # Средняя цена заказа по рекламе = сумма заказов по РК / количество заказов по РК
        if total['ad_orders_count'] > 0:
            total['ad_avg_order_price'] = round(total['ad_orders_sum'] / total['ad_orders_count'], 2)
        else:
            total['ad_avg_order_price'] = 0
        
        # Средняя цена заказа по органике = сумма органических заказов / количество органических заказов
        if (total['organic_orders_count'] or 0) > 0:
            total['organic_avg_order_price'] = round(total['organic_orders_sum'] / total['organic_orders_count'], 2)
        else:
            total['organic_avg_order_price'] = None if total['organic_orders_count'] is None else 0

    # Пересчитываем итоги для каждого артикула отдельно
    for article_number in stats_data['articles_data']:
        article_totals = {
            'all': defaultdict(float),
            'search': defaultdict(float),
            'rack': defaultdict(float)
        }
        
        # Сначала суммируем только абсолютные значения
        for date_str in stats_data['dates']:
            daily_data = stats_data['articles_data'][article_number].get(date_str, {})
            for metric_type in ['all', 'search', 'rack']:
                metrics = daily_data.get(metric_type, {})
                # Суммируем только базовые показатели, не процентные
                article_totals[metric_type]['ad_views'] += metrics.get('ad_views', 0)
                article_totals[metric_type]['ad_clicks'] += metrics.get('ad_clicks', 0)
                article_totals[metric_type]['ad_basket'] += metrics.get('ad_basket', 0)
                article_totals[metric_type]['ad_orders_count'] += metrics.get('ad_orders_count', 0)
                article_totals[metric_type]['ad_orders_sum'] += metrics.get('ad_orders_sum', 0)
                article_totals[metric_type]['ad_cost'] += metrics.get('ad_cost', 0)
                _add_nullable_metric(article_totals[metric_type], 'views', metrics.get('views', 0))
                article_totals[metric_type]['clicks'] += metrics.get('clicks', 0)
                article_totals[metric_type]['basket'] += metrics.get('basket', 0)
                article_totals[metric_type]['orders_count'] += metrics.get('orders_count', 0)
                article_totals[metric_type]['orders_sum'] += metrics.get('orders_sum', 0)
                article_totals[metric_type]['buyouts_count'] += metrics.get('buyouts_count', 0)
                _add_nullable_metric(article_totals[metric_type], 'buyouts_sum', metrics.get('buyouts_sum', 0))
        
        # Теперь пересчитываем процентные показатели на основе суммарных значений
        for metric_type in ['all', 'search', 'rack']:
            total = article_totals[metric_type]
            
            # CTR = клики / показы * 100
            if total['ad_views'] > 0:
                total['ad_ctr'] = round((total['ad_clicks'] / total['ad_views']) * 100, 2)
            else:
                total['ad_ctr'] = 0

            if (total['views'] or 0) > 0:
                total['ctr'] = round((total['clicks'] / total['views']) * 100, 2)
            else:
                total['ctr'] = None if total['views'] is None else 0
            
            # CR1 по РК = корзины РК / клики РК * 100
            if total['ad_clicks'] > 0:
                total['ad_cr1'] = round((total['ad_basket'] / total['ad_clicks']) * 100, 2)
            else:
                total['ad_cr1'] = 0
            
            # CR2 по РК = заказы РК / корзины РК * 100
            if total['ad_basket'] > 0:
                total['ad_cr2'] = round((total['ad_orders_count'] / total['ad_basket']) * 100, 2)
            else:
                total['ad_cr2'] = 0
            
            # CR1 по воронке = общие корзины / общие клики * 100
            if total['clicks'] > 0:
                total['cr1'] = round((total['basket'] / total['clicks']) * 100, 2)
            else:
                total['cr1'] = 0
            
            # CR2 по воронке = общие заказы / общие корзины * 100
            if total['basket'] > 0:
                total['cr2'] = round((total['orders_count'] / total['basket']) * 100, 2)
            else:
                total['cr2'] = 0
            
            # CV = заказы / показы * 100
            if (total['views'] or 0) > 0:
                total['cv'] = round((total['orders_count'] / total['views']) * 100, 2)
            else:
                total['cv'] = None if total['views'] is None else 0
            
            # CPC = затраты / клики
            if total['ad_clicks'] > 0:
                total['cpc'] = round(total['ad_cost'] / total['ad_clicks'], 2)
            else:
                total['cpc'] = 0
            
            # CPO = затраты / заказы
            if total['ad_orders_count'] > 0:
                total['cpo'] = round(total['ad_cost'] / total['ad_orders_count'], 2)
            else:
                total['cpo'] = 0
            
            # CPM = затраты / показы * 1000
            if total['ad_views'] > 0:
                total['cpm'] = round((total['ad_cost'] / total['ad_views']) * 1000, 2)
            else:
                total['cpm'] = 0
            
            # ДРР от заказов по РК = затраты / сумма заказов РК * 100
            if total['ad_orders_sum'] > 0:
                total['drr_ad_orders'] = round((total['ad_cost'] / total['ad_orders_sum']) * 100, 2)
            else:
                total['drr_ad_orders'] = 0
            
            # ДРР от общих заказов = затраты / сумма заказов * 100
            if total['orders_sum'] > 0:
                total['drr_orders'] = round((total['ad_cost'] / total['orders_sum']) * 100, 2)
            else:
                total['drr_orders'] = 0
            
            # ДРР от выкупов = затраты / сумма выкупов * 100
            if total['buyouts_sum'] is not None and total['buyouts_sum'] > 0:
                total['drr_buyouts'] = round((total['ad_cost'] / total['buyouts_sum']) * 100, 2)
            else:
                total['drr_buyouts'] = None if total['buyouts_sum'] is None else 0
            
            # Средняя цена заказа = общая сумма заказов / количество заказов
            if total['orders_count'] > 0:
                total['avg_order_price'] = round(total['orders_sum'] / total['orders_count'], 2)
            else:
                total['avg_order_price'] = 0
            
            # Средняя цена заказа по рекламе = сумма заказов по РК / количество заказов по РК
            if total['ad_orders_count'] > 0:
                total['ad_avg_order_price'] = round(total['ad_orders_sum'] / total['ad_orders_count'], 2)
            else:
                total['ad_avg_order_price'] = 0
        
        # Сохраняем итоги для артикула
        stats_data['articles_data'][article_number]['totals'] = article_totals

    for aggregate in [stats_data['totals'], *(item['totals'] for item in stats_data['articles_data'].values())]:
        for key in ('views', 'clicks', 'basket', 'orders_count', 'orders_sum', 'avg_order_price', 'ctr', 'cr1', 'cr2'):
            aggregate['all']['organic_' + key] = None
    stats_data['data_quality'] = {
        'total_impressions': 'unavailable',
        'organic_attribution': 'unavailable',
        'explanation': 'WB передаёт открытия карточки и рекламные события. Общие показы и отдельная органическая атрибуция не подтверждены.',
    }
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
    """Расчет всех метрик для конкретного типа данных"""
    metrics = {}
    
    if metric_type == 'all':
        # Общие метрики
        metrics['article'] = stat.article_number_WB
        metrics['product_name'] = stat.product_name
        metrics['orders_count'] = stat.total_num_orders or 0
        metrics['orders_sum'] = stat.total_sum_orders or 0
        metrics['avg_order_price'] = round(metrics['orders_sum'] / metrics['orders_count'], 2) if metrics['orders_count'] > 0 else 0
        metrics['buyouts_count'] = stat.buyouts_num or 0
        metrics['buyouts_sum'] = float(stat.buyouts_sum) if stat.buyouts_sum is not None else None
        metrics['buyouts_missing_price_count'] = stat.buyouts_missing_price_count
        metrics['views'] = None  # No supported total-impressions source, including historical rows.
        metrics['clicks'] = stat.total_clicks or 0
        metrics['basket'] = stat.total_basket or 0
        metrics['comments'] = stat.comments or ''
        metrics['img_url'] = stat.img_url
        
        # Рекламные метрики
        metrics['ad_cost'] = stat.adv_expenses or 0
        metrics['ad_views'] = stat.views_PK or 0
        metrics['ad_clicks'] = stat.clicks_PK or 0
        metrics['ad_basket'] = stat.basket_PK or 0
        metrics['ad_orders_count'] = stat.orders_num_PK or 0
        metrics['ad_orders_sum'] = stat.orders_sum_PK or 0
        metrics['ad_avg_order_price'] = round(metrics['ad_orders_sum'] / metrics['ad_orders_count'], 2) if metrics['ad_orders_count'] > 0 else 0
        
        # Органические метрики (рассчитываются как разница между общими и рекламными)
        # Advertising attribution and funnel totals do not establish an
        # exclusive partition. Subtraction is not a measured organic channel.
        for key in ('views', 'clicks', 'basket', 'orders_count', 'orders_sum', 'avg_order_price'):
            metrics['organic_' + key] = None
        
    elif metric_type == 'search':
        # Метрики для поиска (АУК)
        metrics['views'] = stat.views_AYK or 0
        metrics['clicks'] = stat.clicks_AYK or 0
        metrics['basket'] = stat.basket_AYK or 0
        metrics['orders_count'] = stat.orders_AYK or 0
        metrics['ad_cost'] = stat.cost_AYK or 0
        metrics['ad_views'] = metrics['views']
        metrics['ad_clicks'] = metrics['clicks']
        metrics['ad_basket'] = metrics['basket']
        metrics['ad_orders_count'] = metrics['orders_count']
        # Для поиска используем общую сумму заказов как приближение
        metrics['ad_orders_sum'] = stat.total_sum_orders or 0
        
    elif metric_type == 'rack':
        # Метрики для размещения (АРК)
        metrics['views'] = stat.views_APK or 0
        metrics['clicks'] = stat.clicks_APK or 0
        metrics['basket'] = stat.basket_APK or 0
        metrics['orders_count'] = stat.orders_APK or 0
        metrics['ad_cost'] = stat.cost_APK or 0
        metrics['ad_views'] = metrics['views']
        metrics['ad_clicks'] = metrics['clicks']
        metrics['ad_basket'] = metrics['basket']
        metrics['ad_orders_count'] = metrics['orders_count']
        # Для размещения используем общую сумму заказов как приближение
        metrics['ad_orders_sum'] = stat.total_sum_orders or 0
    
    # Расчет производных метрик для всех типов
    # CTR
    metrics['ctr'] = None if metrics.get('views') is None else (round(metrics['clicks'] / metrics['views'] * 100, 2) if metrics['views'] > 0 else 0)
    metrics['ad_ctr'] = round((metrics.get('ad_clicks', 0) / metrics.get('ad_views', 1)) * 100, 2) if metrics.get('ad_views', 0) > 0 else 0
    metrics['organic_ctr'] = None
    
    # CR1
    metrics['cr1'] = round((metrics.get('basket', 0) / metrics.get('clicks', 1)) * 100, 2) if metrics.get('clicks', 0) > 0 else 0
    metrics['ad_cr1'] = round((metrics.get('ad_basket', 0) / metrics.get('ad_clicks', 1)) * 100, 2) if metrics.get('ad_clicks', 0) > 0 else 0
    metrics['organic_cr1'] = None
    
    # CR2
    metrics['cr2'] = round((metrics.get('orders_count', 0) / metrics.get('basket', 1)) * 100, 2) if metrics.get('basket', 0) > 0 else 0
    metrics['ad_cr2'] = round((metrics.get('ad_orders_count', 0) / metrics.get('ad_basket', 1)) * 100, 2) if metrics.get('ad_basket', 0) > 0 else 0
    metrics['organic_cr2'] = None
    
    # CV
    metrics['ad_cv'] = round((metrics.get('ad_orders_count', 0) / metrics.get('ad_views', 1)) * 100, 2) if metrics.get('ad_views', 0) > 0 else 0
    
    # CPC, CPO, CPM
    metrics['cpc'] = round(metrics.get('ad_cost', 0) / metrics.get('ad_clicks', 1), 2) if metrics.get('ad_clicks', 0) > 0 else 0
    metrics['cpo'] = round(metrics.get('ad_cost', 0) / metrics.get('ad_orders_count', 1), 2) if metrics.get('ad_orders_count', 0) > 0 else 0
    metrics['cpm'] = round((metrics.get('ad_cost', 0) / metrics.get('ad_views', 1)) * 1000, 2) if metrics.get('ad_views', 0) > 0 else 0
    
    # ДРР метрики
    metrics['drr_orders'] = round((metrics.get('ad_cost', 0) / metrics.get('orders_sum', 1)) * 100, 2) if metrics.get('orders_sum', 0) > 0 else 0
    metrics['drr_ad_orders'] = round((metrics.get('ad_cost', 0) / metrics.get('ad_orders_sum', 1)) * 100, 2) if metrics.get('ad_orders_sum', 0) > 0 else 0
    metrics['drr_organic_orders'] = None
    buyouts_sum = metrics.get('buyouts_sum', 0)
    metrics['drr_buyouts'] = None if buyouts_sum is None else (round(metrics.get('ad_cost', 0) / buyouts_sum * 100, 2) if buyouts_sum > 0 else 0)
    
    return metrics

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
    delete_pattern = getattr(cache, "delete_pattern", None)
    if not callable(delete_pattern):
        # LocMemCache is used in tests/local demos and has no safe key scan.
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
        'articles_data': {k: dict(v) for k, v in stats_data['articles_data'].items()}
    }
