from django.contrib.auth.decorators import login_required, user_passes_test
from django.shortcuts import render
from django.http import JsonResponse
from django.views.decorators.http import require_GET
from django.utils import timezone
from datetime import timedelta
from django.db.models import Count, Q
from django.db.models.functions import TruncDate
import json

from accounts.models import User
from accounts.utils.traffic_analysis import (
    get_top_converting_sources,
    get_traffic_stats,
    human_traffic_sources,
    normalize_period_days,
)

def is_staff_user(user):
    return user.is_staff or user.is_superuser

@login_required
@user_passes_test(is_staff_user)
def traffic_dashboard(request):
    """Главный дашборд статистики трафика"""
    period = request.GET.get('period', '30')
    
    days = normalize_period_days(period)
    
    # Основная статистика
    stats = get_traffic_stats(days=days)
    top_sources = get_top_converting_sources(limit=15)
    anonymous_stats = get_anonymous_traffic_stats(days=days)
    
    # Общая статистика
    total_visits = sum(stat['total_visits'] for stat in stats)
    total_conversions = sum(stat['conversions'] for stat in stats)
    overall_conversion_rate = round((total_conversions / total_visits * 100), 2) if total_visits > 0 else 0
    
    # Статистика по дням (для графиков)
    daily_stats = get_daily_traffic_stats(days)

    # Расчет воронки конверсии
    anonymous_visits = sum(stat['total_visits'] for stat in anonymous_stats)
    conversion_funnel_rate = round((total_conversions / anonymous_visits * 100), 2) if anonymous_visits > 0 else 0
    
    # Топ кампаний
    campaign_stats = get_campaign_stats(days)
    
    context = {
        'stats': stats,
        'top_sources': top_sources,
        'anonymous_stats': anonymous_stats,
        'daily_stats': json.dumps(daily_stats),
        'campaign_stats': campaign_stats[:10],
        'total_visits': total_visits,
        'total_conversions': total_conversions,
        'anonymous_visits': anonymous_visits,
        'overall_conversion_rate': overall_conversion_rate,
        'conversion_funnel_rate': conversion_funnel_rate,
        'selected_period': days,
    }
    
    return render(request, 'trafic_statistic/traffic_dashboard.html', context)

@login_required
@user_passes_test(is_staff_user)
def user_acquisition_dashboard(request):
    """Дашборд привлечения пользователей"""
    period = request.GET.get('period', '30')
    
    days = normalize_period_days(period)
    
    # Статистика по пользователям
    user_stats = get_user_acquisition_stats(days)
    source_effectiveness = get_source_effectiveness_stats(days)
    
    context = {
        'user_stats': user_stats,
        'source_effectiveness': source_effectiveness,
        'selected_period': days,
    }
    
    return render(request, 'trafic_statistic/user_acquisition_dashboard.html', context)

@login_required
@user_passes_test(is_staff_user) 
def realtime_traffic(request):
    """Дашборд реального времени"""
    # Последние визиты (последние 24 часа)
    recent_visits = human_traffic_sources().filter(
        first_visit__gte=timezone.now() - timedelta(hours=24)
    ).select_related('user').order_by('-first_visit')[:50]
    
    # Статистика за сегодня
    today_stats = get_today_traffic_stats()
    
    # Активные источники сегодня
    active_sources = get_active_sources_today()
    
    context = {
        'recent_visits': recent_visits,
        'today_stats': today_stats,
        'active_sources': active_sources,
    }
    
    return render(request, 'trafic_statistic/realtime_traffic.html', context)

# Вспомогательные функции для данных
def get_daily_traffic_stats(days=30):
    """Статистика по дням для графиков"""
    days = normalize_period_days(days)
    start_date = timezone.now() - timedelta(days=days)
    
    daily_data = human_traffic_sources().filter(
        first_visit__gte=start_date
    ).annotate(
        date=TruncDate('first_visit')
    ).values('date').annotate(
        visitors=Count('id'),
        conversions=Count('id', filter=Q(converted=True)),
    ).order_by('date')
    
    # Форматируем для Chart.js
    dates = []
    visits = []
    conversions = []
    conversion_rates = []
    
    for day in daily_data:
        dates.append(day['date'].strftime('%Y-%m-%d'))
        visits.append(day['visitors'])
        conversions.append(day['conversions'])
        rate = round((day['conversions'] / day['visitors'] * 100), 2) if day['visitors'] > 0 else 0
        conversion_rates.append(rate)
    
    return {
        'dates': dates,
        'visitors': visits,
        # Backward-compatible alias for removed Django templates.
        'visits': visits,
        'conversions': conversions,
        'conversion_rates': conversion_rates
    }

def get_campaign_stats(days=30):
    """Статистика по кампаниям"""
    days = normalize_period_days(days)
    start_date = timezone.now() - timedelta(days=days)
    
    campaigns = human_traffic_sources().filter(
        first_visit__gte=start_date
    ).exclude(utm_campaign__isnull=True).exclude(utm_campaign='').values(
        'utm_campaign', 'utm_source', 'utm_medium'
    ).annotate(
        visitors=Count('id'),
        conversions=Count('id', filter=Q(converted=True)),
    ).order_by('-visitors')
    
    # Вычисляем conversion_rate в Python
    for campaign in campaigns:
        campaign['conversion_rate'] = round(
            (campaign['conversions'] / campaign['visitors'] * 100) if campaign['visitors'] > 0 else 0,
            2
        )
        campaign['visits'] = campaign['visitors']
    
    return list(campaigns)

def get_user_acquisition_stats(days=30):
    """Статистика привлечения пользователей"""
    days = normalize_period_days(days)
    start_date = timezone.now() - timedelta(days=days)
    
    # Новые пользователи по источникам (только конвертированные)
    new_users_stats = human_traffic_sources().filter(
        first_visit__gte=start_date,
        converted=True
    ).values(
        'utm_source', 'utm_medium'
    ).annotate(
        new_users=Count('user', distinct=True)
    ).order_by('-new_users')
    
    # Общее количество новых пользователей (все зарегистрированные)
    total_new_users = User.objects.filter(
        date_joined__gte=start_date
    ).count()
    
    return {
        'new_users_stats': list(new_users_stats),
        'total_new_users': total_new_users
    }

def get_source_effectiveness_stats(days=30):
    """Эффективность источников по конверсии"""
    days = normalize_period_days(days)
    start_date = timezone.now() - timedelta(days=days)
    
    effectiveness = human_traffic_sources().filter(
        first_visit__gte=start_date
    ).values('utm_source').annotate(
        visitors=Count('id'),
        conversions=Count('id', filter=Q(converted=True))
    ).order_by('-conversions')
    
    # Вычисляем conversion_rate в Python
    for source in effectiveness:
        source['conversion_rate'] = round(
            (source['conversions'] / source['visitors'] * 100) if source['visitors'] > 0 else 0,
            2
        )
        source['total_visits'] = source['visitors']
    
    # Сортируем по conversion_rate
    return sorted(effectiveness, key=lambda x: x['conversion_rate'], reverse=True)

def get_today_traffic_stats():
    """Статистика за сегодня"""
    today = timezone.now().date()
    
    today_data = human_traffic_sources().filter(
        first_visit__date=today
    ).aggregate(
        total_visitors=Count('id'),
        conversions=Count('id', filter=Q(converted=True)),
    )
    today_data['total_visits'] = today_data['total_visitors']
    today_data['unique_visitors'] = today_data['total_visitors']
    
    return today_data

def get_active_sources_today():
    """Активные источники сегодня"""
    today = timezone.now().date()
    
    sources = list(human_traffic_sources().filter(
        first_visit__date=today
    ).values('utm_source', 'utm_medium').annotate(
        visitors=Count('id'),
        conversions=Count('id', filter=Q(converted=True))
    ).order_by('-visitors')[:10])
    for source in sources:
        source['visits'] = source['visitors']
    return sources

# API endpoints
@require_GET
@login_required
@user_passes_test(is_staff_user)
def traffic_stats_api(request):
    """API для получения статистики трафика"""
    period = request.GET.get('period', '30')
    
    days = normalize_period_days(period)
    
    stats = get_traffic_stats(days=days)
    daily_stats = get_daily_traffic_stats(days)
    
    data = {
        'period_days': days,
        'sources': list(stats),
        'daily_data': daily_stats,
        'summary': {
            'total_visitors': sum(stat['visitors'] for stat in stats),
            'total_visits': sum(stat['total_visits'] for stat in stats),
            'total_conversions': sum(stat['conversions'] for stat in stats),
        }
    }
    
    return JsonResponse(data)

@require_GET
@login_required
@user_passes_test(is_staff_user)
def realtime_traffic_api(request):
    """API для данных реального времени"""
    today_stats = get_today_traffic_stats()
    active_sources = list(get_active_sources_today())
    
    # Последние 10 конверсий
    recent_conversions = list(
        human_traffic_sources().filter(
            converted=True,
            converted_at__gte=timezone.now() - timedelta(hours=24)
        ).select_related('user').order_by('-converted_at').values(
            'user__username', 'utm_source', 'utm_medium', 'converted_at'
        )[:10]
    )
    
    data = {
        'today_stats': today_stats,
        'active_sources': active_sources,
        'recent_conversions': recent_conversions,
        'timestamp': timezone.now().isoformat()
    }
    
    return JsonResponse(data)

def get_anonymous_traffic_stats(days=30):
    """Статистика по анонимному трафику"""
    days = normalize_period_days(days)
    start_date = timezone.now() - timedelta(days=days)
    
    stats = human_traffic_sources().filter(
        first_visit__gte=start_date,
        user__isnull=True  # Только анонимный трафик
    ).values(
        'utm_source', 'utm_medium'
    ).annotate(
        visitors=Count('id'),
        conversions=Count('id', filter=Q(converted=True)),
    ).order_by('-visitors')
    
    # Вычисляем conversion_rate для анонимного трафика
    for stat in stats:
        stat['conversion_rate'] = round(
            (stat['conversions'] / stat['visitors'] * 100) if stat['visitors'] > 0 else 0,
            2
        )
        stat['total_visits'] = stat['visitors']
    
    return list(stats)
