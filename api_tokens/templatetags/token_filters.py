from django import template
from datetime import timedelta

register = template.Library()

@register.filter
def add_days(value, days):
    """Добавляет дни к дате"""
    if value:
        return value + timedelta(days=days)
    return value