from django.db import models
from accounts.models import User
from api_tokens.models import UserWBToken

class Statics(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='advertising_stats', verbose_name='Пользователь')
    token = models.ForeignKey(UserWBToken, on_delete=models.CASCADE, related_name='stats', verbose_name='Токен')
    token_name = models.CharField(max_length=100, null=True, blank=True, verbose_name="Имя кабинета")
    img_url = models.URLField(null=True, blank=True, verbose_name='Ссылка на изображение')
    date = models.DateField(verbose_name='Дата')
    article_number_WB = models.CharField(max_length=100, verbose_name='Артикул товара WB')
    article_number_seller = models.CharField(max_length=100, verbose_name='Артикул товара продавца')
    product_name = models.CharField(max_length=255, verbose_name='Название товара')
    total_num_orders = models.IntegerField(null=True, blank=True, verbose_name="Общее количество заказов")
    total_sum_orders = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True, verbose_name="Общая сумма заказов")
    total_views = models.IntegerField(null=True, blank=True, verbose_name="Показы всего")
    total_clicks = models.IntegerField(null=True, blank=True, verbose_name="Клики всего")
    total_basket = models.IntegerField(null=True, blank=True, verbose_name="Корзина всего")
    adv_expenses = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True, verbose_name="Рекламные расходы")
    ad_spend_source = models.CharField(max_length=32, default="legacy_unverified")
    views_PK = models.IntegerField(null=True, blank=True, verbose_name="Показы по РК")
    clicks_PK = models.IntegerField(null=True, blank=True, verbose_name="Клики по РК")
    basket_PK = models.IntegerField(null=True, blank=True, verbose_name="Корзина из РК")
    orders_num_PK = models.IntegerField(null=True, blank=True, verbose_name="Количество заказов с РК")
    orders_sum_PK = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True, verbose_name="Сумма заказов с РК")
    avg_spp = models.FloatField(null=True, blank=True, verbose_name='Среднее значение СПП')
    views_AYK = models.IntegerField(null=True, blank=True, verbose_name="АУК показы")
    clicks_AYK = models.IntegerField(null=True, blank=True, verbose_name="АУК клики")
    basket_AYK = models.IntegerField(null=True, blank=True, verbose_name="АУК корзина")
    orders_AYK = models.IntegerField(null=True, blank=True, verbose_name="АУК заказы")
    cost_AYK = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True, verbose_name="АУК затраты")
    views_APK = models.IntegerField(null=True, blank=True, verbose_name="АРК показы")
    clicks_APK = models.IntegerField(null=True, blank=True, verbose_name="АРК клики")
    basket_APK = models.IntegerField(null=True, blank=True, verbose_name="АРК корзина")
    orders_APK = models.IntegerField(null=True, blank=True, verbose_name="АРК заказы")
    cost_APK = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True, verbose_name="АРК затраты")
    buyouts_num = models.IntegerField(null=True, blank=True, verbose_name="Количество выкупов")
    buyouts_sum = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True, verbose_name="Сумма выкупов")
    buyouts_missing_price_count = models.PositiveIntegerField(default=0, verbose_name="Выкупы без подтверждённой цены")
    openCardCount = models.IntegerField(null=True, blank=True, verbose_name="Открытия карточки")
    addToCartCount = models.IntegerField(null=True, blank=True, verbose_name="Добавления в корзину")
    comments = models.TextField(null=True, blank=True, verbose_name='Комментарии')

    class Meta:
        unique_together = ['user', 'token', 'date', 'article_number_WB']
        indexes = [
            models.Index(fields=['user', 'token', 'date', 'article_number_WB']),
            models.Index(fields=['date', 'article_number_WB']),
            models.Index(fields=['token', 'article_number_WB', '-date'], name='stats_token_sku_latest'),
            models.Index(fields=['token', 'date'], name='stats_token_period'),
            models.Index(fields=['user', 'date']),
            models.Index(fields=['article_number_WB']),
            models.Index(fields=['date', 'article_number_WB', 'user']),
        ]
        verbose_name = "Статистика"
        verbose_name_plural = "Статистики"

    def __str__(self):
        return f"Статистика на {self.article_number_WB} от {self.date}"


class HistorySync(models.Model):
    """One durable, bounded cursor per cabinet. No credentials or raw responses."""
    token = models.OneToOneField(UserWBToken, on_delete=models.CASCADE, related_name="history_sync")
    credential = models.CharField(max_length=64)
    articles = models.JSONField()
    requested = models.PositiveIntegerField()
    start = models.DateField()
    end = models.DateField()
    checked = models.PositiveIntegerField(default=0)
    returned = models.PositiveIntegerField(default=0)
    observed_days = models.PositiveIntegerField(default=0)
    incomplete = models.PositiveIntegerField(default=0)
    phase = models.CharField(max_length=20, default="history")
    report_id = models.UUIDField(null=True)
    attempts = models.PositiveIntegerField(default=0)
    due = models.DateTimeField(null=True, db_index=True)
    # A long backfill may still be running when the daily scheduler fires.
    pending_daily = models.DateField(null=True)
    # Position within a multi-day batch. checked/returned count completed batches only.
    cursor_day = models.DateField(null=True)
    batch_returned = models.JSONField(default=list)
    updated = models.DateTimeField(auto_now=True)
    started = models.DateTimeField()
