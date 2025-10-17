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