from django import template
from datetime import datetime

register = template.Library()

@register.filter
def get_item(dictionary, key):
    """
    Safe dictionary item access with None handling
    """
    if dictionary is None:
        return None
    return dictionary.get(key)

@register.filter
def format_date_string(value):
    try:
        return datetime.strptime(value, "%Y-%m-%d").strftime("%d.%m.%Y")
    except (ValueError, TypeError):
        return value
    
@register.filter
def div(value, arg):
    """Деление значения на аргумент"""
    try:
        return float(value) / float(arg)
    except (ValueError, ZeroDivisionError):
        return 0

@register.filter
def mul(value, arg):
    """Умножение значения на аргумент"""
    try:
        return float(value) * float(arg)
    except ValueError:
        return 0

@register.filter
def subtract(value, arg):
    """Вычитает arg из value"""
    try:
        return float(value) - float(arg)
    except (ValueError, TypeError):
        return 0
    
@register.filter
def calculate_percentage_change(value1, value2):
    """
    Calculate percentage change between two values.
    Returns formatted string with percentage.
    """
    try:
        # Convert to float if they are strings
        if isinstance(value1, str):
            value1 = float(value1.replace(',', '').replace(' ', '')) if value1 else 0
        else:
            value1 = float(value1) if value1 else 0
            
        if isinstance(value2, str):
            value2 = float(value2.replace(',', '').replace(' ', '')) if value2 else 0
        else:
            value2 = float(value2) if value2 else 0
        
        # Handle division by zero and zero values
        if value2 == 0:
            if value1 == 0:
                return "0%"
            else:
                return "∞"  # or "N/A" depending on your preference
        
        # Calculate percentage change
        change = ((value2 - value1) / value1) * 100
        
        # Format the result
        if change > 0:
            return f"+{change:.1f}%"
        elif change < 0:
            return f"{change:.1f}%"
        else:
            return "0%"
            
    except (ValueError, TypeError, ZeroDivisionError):
        return "N/A"

@register.filter
def index(indexable, i):
    try:
        return indexable[i]
    except (IndexError, TypeError):
        return None
    
@register.filter
def multiply(value, arg):
    """Умножает значение на аргумент"""
    try:
        return int(value) * int(arg)
    except (ValueError, TypeError):
        return 0
    
@register.filter
def get_cluster_color(cluster_name):
    """Возвращает выразительный цвет для кластера в стиле GlaDO System"""
    colors = {
        'Центральный': '#00B4FF',           # Основной синий GlaDO
        'Приволжский': '#FF7B00',           # Оранжевый акцент
        'Южный + Северо-Кавказский': '#00FF88', # Зеленый успеха
        'Уральский': '#FF44AA',             # Розовый/пурпурный
        'Северо-Западный': '#FFD700',       # Золотой
        'Казахстан': '#9D4EDD',             # Фиолетовый
        'Дальневосточный + Сибирский': '#00E5FF', # Бирюзовый
        'Беларусь': '#FF6B6B',              # Красный
        'Армения': '#4ECDC4',               # Мятный
        'Грузия': '#FFAA00',                # Янтарный
        'Узбекистан': '#7BED9F',             # Светло-зеленый
        'Кыргызстан': '#FF6B9D'             # Розовый
    }
    return colors.get(cluster_name, '#6C757D')  # Серый по умолчанию

@register.filter
def get_cluster_color_light(cluster_name):
    """Возвращает светлый цвет для склада в стиле GlaDO System"""
    colors = {
        'Центральный': 'rgba(0, 180, 255, 0.15)',           # Светло-синий
        'Приволжский': 'rgba(255, 123, 0, 0.15)',          # Светло-оранжевый
        'Южный + Северо-Кавказский': 'rgba(0, 255, 136, 0.15)', # Светло-зеленый
        'Уральский': 'rgba(255, 68, 170, 0.15)',           # Светло-розовый
        'Северо-Западный': 'rgba(255, 215, 0, 0.15)',      # Светло-золотой
        'Казахстан': 'rgba(157, 78, 221, 0.15)',           # Светло-фиолетовый
        'Дальневосточный + Сибирский': 'rgba(0, 229, 255, 0.15)', # Светло-бирюзовый
        'Беларусь': 'rgba(255, 107, 107, 0.15)',           # Светло-красный
        'Армения': 'rgba(78, 205, 196, 0.15)',             # Светло-мятный
        'Грузия': 'rgba(255, 170, 0, 0.15)',               # Светло-янтарный
        'Узбекистан': 'rgba(123, 237, 159, 0.15)',          # Светло-зеленый
        'Кыргызстан': 'rgba(255, 107, 157, 0.15)'          # Светло-розовый
    }
    return colors.get(cluster_name, 'rgba(108, 117, 125, 0.1)')  # Светло-серый по умолчанию