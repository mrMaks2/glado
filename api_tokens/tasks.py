from celery import shared_task
from django.utils import timezone
from datetime import timedelta
from api_tokens.models import TOKEN_RETENTION_DAYS, UserWBToken

@shared_task
def cleanup_expired_tokens():
    """Очистка токенов, удаленных более недели назад"""
    expiration_date = timezone.now() - timedelta(days=TOKEN_RETENTION_DAYS)
    expired_tokens = UserWBToken.objects.filter(
        deleted_at__isnull=False,
        deleted_at__lte=expiration_date
    )
    
    count = expired_tokens.count()
    for token in expired_tokens.iterator():
        token.delete(soft_delete=False)  # Полное удаление
    
    return f"Удалено {count} устаревших токенов"
