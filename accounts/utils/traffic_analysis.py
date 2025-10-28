from django.db.models import Count, Q
from django.utils import timezone
from datetime import timedelta
from accounts.models import TrafficSource

def get_traffic_stats(days=30):
    """Статистика трафика за указанный период"""
    start_date = timezone.now() - timedelta(days=days)
    
    stats = TrafficSource.objects.filter(
        first_visit__gte=start_date
    ).values(
        'utm_source', 'utm_medium'
    ).annotate(
        total_visits=Count('id'),
        conversions=Count('id', filter=Q(converted=True)),
        unique_users=Count('user', distinct=True)
    ).order_by('-total_visits')
    
    # Расчет конверсии
    for stat in stats:
        if stat['total_visits'] > 0:
            stat['conversion_rate'] = round((stat['conversions'] / stat['total_visits']) * 100, 2)
        else:
            stat['conversion_rate'] = 0
    
    return stats

def get_top_converting_sources(limit=10):
    """Топ источников по конверсии"""
    return TrafficSource.objects.filter(
        converted=True
    ).values(
        'utm_source', 'utm_medium', 'utm_campaign'
    ).annotate(
        conversions=Count('id'),
        total_visits=Count('id')
    ).order_by('-conversions')[:limit]

def get_user_acquisition_data(user):
    """Данные о привлечении конкретного пользователя"""
    return TrafficSource.objects.filter(user=user).order_by('first_visit').first()