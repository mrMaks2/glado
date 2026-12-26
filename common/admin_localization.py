from types import MethodType

from django.contrib import admin


APP_LABELS = {
    "auth": "Пользователи и права доступа",
    "token_blacklist": "JWT-токены",
    "accounts": "Пользователи и подписки",
    "api_tokens": "WB API-токены",
    "statistics_app": "Статистика",
    "payments": "Платежи",
    "product_cards": "Карточки товаров",
    "unit_economics": "Юнит-экономика",
    "feedback_tools": "Отзывы и автоответы WB",
    "ab_tests": "A/B-тесты изображений",
    "workspaces": "Организации и рабочие столы",
    "catalog": "Каталог товаров",
    "support_chat": "Поддержка",
}


MODEL_LABELS = {
    "auth.Group": ("Группа", "Группы"),
    "token_blacklist.OutstandingToken": ("Активный JWT-токен", "Активные JWT-токены"),
    "token_blacklist.BlacklistedToken": ("Заблокированный JWT-токен", "Заблокированные JWT-токены"),
    "accounts.User": ("Пользователь", "Пользователи"),
    "accounts.UserProfile": ("Профиль пользователя", "Профили пользователей"),
    "accounts.TrafficSource": ("Источник трафика", "Источники трафика"),
    "accounts.Subscription": ("Подписка", "Подписки"),
    "api_tokens.UserWBToken": ("WB API-токен", "WB API-токены"),
    "statistics_app.Statics": ("Статистика товара", "Статистика товаров"),
    "payments.Payment": ("Платёж", "Платежи"),
    "product_cards.ProductCardSnapshot": ("Снимок карточки товара", "Снимки карточек товаров"),
    "product_cards.ProductCardMediaVersion": ("Медиафайл карточки", "Медиафайлы карточек"),
    "unit_economics.ProductCost": ("Себестоимость товара", "Себестоимость товаров"),
    "feedback_tools.AutoReplyRule": ("Правило автоответов", "Правила автоответов"),
    "feedback_tools.FeedbackReplyLog": ("Лог автоответа", "Логи автоответов"),
    "ab_tests.ABTest": ("A/B-тест", "A/B-тесты"),
    "ab_tests.ABTestVariant": ("Вариант A/B-теста", "Варианты A/B-тестов"),
    "ab_tests.ABTestInterval": ("Интервал A/B-теста", "Интервалы A/B-тестов"),
    "ab_tests.ABStatSnapshot": ("Снимок статистики A/B-теста", "Снимки статистики A/B-тестов"),
    "ab_tests.ABTestLog": ("Событие A/B-теста", "События A/B-тестов"),
    "workspaces.Organization": ("Организация", "Организации"),
    "workspaces.Workspace": ("Рабочий стол", "Рабочие столы"),
    "workspaces.Membership": ("Участник рабочего стола", "Участники рабочих столов"),
    "workspaces.WorkspaceInvitation": ("Приглашение", "Приглашения"),
    "workspaces.AuditEvent": ("Событие аудита", "События аудита"),
    "workspaces.WorkspaceTask": ("Задача", "Задачи"),
    "workspaces.Notification": ("Уведомление", "Уведомления"),
    "workspaces.NotificationDelivery": ("Доставка уведомления", "Доставки уведомлений"),
    "workspaces.AutomationPolicy": ("Политика автоматизации", "Политики автоматизации"),
    "workspaces.AutomationRun": ("Запуск автоматизации", "Запуски автоматизаций"),
    "catalog.MarketplaceCabinet": ("Кабинет маркетплейса", "Кабинеты маркетплейса"),
    "catalog.Product": ("Товар", "Товары"),
    "catalog.CabinetProduct": ("Товар кабинета", "Товары кабинетов"),
    "catalog.ProductVariant": ("Вариант товара", "Варианты товаров"),
    "catalog.ProductSnapshot": ("Снимок показателей товара", "Снимки показателей товаров"),
    "catalog.SyncState": ("Состояние синхронизации", "Состояния синхронизации"),
    "support_chat.SupportConversation": ("Обращение в поддержку", "Обращения в поддержку"),
    "support_chat.SupportMessage": ("Сообщение поддержки", "Сообщения поддержки"),
    "support_chat.SupportReadState": ("Состояние прочтения", "Состояния прочтения"),
    "support_chat.SupportTelegramDelivery": ("Доставка в Telegram", "Доставки в Telegram"),
    "support_chat.SubscriptionExpiryNotice": (
        "Уведомление об окончании подписки",
        "Уведомления об окончании подписки",
    ),
}


FIELD_LABELS = {
    "ad_spend_source": "Источник расходов на рекламу",
    "source_fingerprint": "Отпечаток исходных данных",
    "id": "ID",
    "accepted_at": "Дата принятия",
    "accepted_by": "Принял приглашение",
    "action": "Действие",
    "action_url": "Ссылка действия",
    "actor": "Инициатор",
    "actual_duration_seconds": "Фактическая длительность, сек.",
    "ad_spend": "Расходы на рекламу",
    "after": "Значение после",
    "anomaly_threshold_percent": "Порог аномалии, %",
    "archived_at": "Дата архивации",
    "assignee": "Ответственный",
    "atbs": "Добавления в корзину",
    "atbs_delta": "Изменение добавлений в корзину",
    "attempt": "Попытка",
    "attempts": "Количество попыток",
    "author_role": "Роль автора",
    "automation_type": "Тип автоматизации",
    "barcode": "Штрихкод",
    "before": "Значение до",
    "blacklisted_at": "Дата блокировки",
    "body": "Текст сообщения",
    "brand": "Бренд",
    "business_date": "Дата статистики",
    "cabinet": "Кабинет",
    "cabinet_product": "Товар кабинета",
    "campaign_ids": "ID рекламных кампаний",
    "can_rollback": "Доступен откат",
    "captured_at": "Дата снимка",
    "category": "Категория",
    "channel": "Канал",
    "channels": "Каналы",
    "clicks": "Клики",
    "clicks_delta": "Изменение кликов",
    "completed_at": "Дата завершения",
    "confirmation_threshold_percent": "Порог подтверждения, %",
    "content_type": "Тип содержимого",
    "conversation": "Обращение",
    "cost": "Расходы",
    "cost_delta": "Изменение расходов",
    "created_at": "Дата создания",
    "created_by": "Создал",
    "current_cycle": "Текущий цикл",
    "current_interval_number": "Номер текущего интервала",
    "current_variant": "Текущий вариант",
    "cycle_number": "Номер цикла",
    "daily_budget": "Дневной бюджет",
    "daily_limit": "Дневной лимит",
    "data": "Данные",
    "data_quality": "Качество данных",
    "days_before": "Дней до окончания",
    "delivered_at": "Дата доставки",
    "description": "Описание",
    "destination": "Получатель",
    "details": "Подробности",
    "dry_run_by_default": "Предпросмотр по умолчанию",
    "due_date": "Срок",
    "email": "Электронная почта",
    "end_snapshot": "Конечный снимок",
    "ended_at": "Дата окончания",
    "endpoint": "Адрес API",
    "entity_id": "ID сущности",
    "entity_type": "Тип сущности",
    "error": "Ошибка",
    "error_code": "Код ошибки",
    "error_message": "Текст ошибки",
    "errors": "Ошибки",
    "expires_at": "Срок действия",
    "external_id": "Внешний ID",
    "feedback_id": "ID отзыва",
    "file": "Файл",
    "file_size": "Размер файла",
    "final_action": "Итоговое действие",
    "final_summary": "Итоговые данные",
    "fingerprint": "Контрольный отпечаток",
    "first_seen_at": "Впервые обнаружен",
    "http_status": "HTTP-статус",
    "included_in_totals": "Учитывать в итогах",
    "interval_minutes": "Длительность интервала, мин.",
    "invalid_reason": "Причина исключения",
    "invited_by": "Пригласил",
    "ip_address": "IP-адрес",
    "is_active": "Активен",
    "is_enabled": "Включено",
    "is_extended": "Продлён",
    "is_valid": "Корректен",
    "jti": "ID JWT-токена",
    "kill_switch": "Аварийная остановка",
    "kind": "Тип уведомления",
    "last_attempt_at": "Последняя попытка",
    "last_error": "Последняя ошибка",
    "last_message_at": "Последнее сообщение",
    "last_read_message": "Последнее прочитанное сообщение",
    "last_run_at": "Последний запуск",
    "last_seen_at": "Последний раз обнаружен",
    "last_success_at": "Последнее успешное выполнение",
    "last_synced_at": "Последняя синхронизация",
    "level": "Уровень",
    "marketplace": "Маркетплейс",
    "max_daily_change_percent": "Максимальное изменение за день, %",
    "max_step_percent": "Максимальный шаг, %",
    "max_value": "Максимальное значение",
    "media_type": "Тип медиафайла",
    "message": "Сообщение",
    "metadata": "Метаданные",
    "method": "HTTP-метод",
    "metrics": "Показатели",
    "min_value": "Минимальное значение",
    "name": "Название",
    "next_action_at": "Следующее действие",
    "nm_id": "Артикул WB",
    "notification": "Уведомление",
    "notification_channels": "Каналы уведомлений",
    "only_unanswered": "Только отзывы без ответа",
    "orders": "Заказы",
    "orders_delta": "Изменение заказов",
    "organization": "Организация",
    "original_filename": "Исходное имя файла",
    "original_media": "Исходные медиафайлы",
    "original_name": "Исходное имя",
    "owner": "Владелец",
    "parameters": "Параметры",
    "permissions": "Права доступа",
    "photo_number": "Номер фотографии",
    "policy": "Политика автоматизации",
    "position": "Позиция",
    "price": "Цена",
    "priority": "Приоритет",
    "product": "Товар",
    "published_url": "Опубликованный URL",
    "rating": "Оценка",
    "raw_response": "Исходный ответ API",
    "read_at": "Дата прочтения",
    "reason": "Причина",
    "request_id": "ID запроса",
    "request_time": "Время запроса",
    "requester": "Автор обращения",
    "resolved_at": "Дата решения",
    "response_hash": "Хеш ответа",
    "response_text": "Текст ответа",
    "response_time": "Время ответа",
    "retries": "Повторные попытки",
    "retryable": "Можно повторить",
    "revenue": "Выручка",
    "role": "Роль",
    "rollback_of": "Исходный запуск для отката",
    "rotation_mode": "Режим ротации",
    "rule": "Правило",
    "runtime": "Состояние выполнения",
    "sale_price": "Цена со скидкой",
    "schedule": "Расписание",
    "scheduled_at": "Запланирован на",
    "seller_id": "ID продавца WB",
    "sender": "Отправитель",
    "sequence_number": "Порядковый номер",
    "session_key": "Ключ сессии",
    "settings": "Настройки",
    "severity": "Важность",
    "sha256": "Контрольная сумма SHA-256",
    "size": "Размер",
    "slug": "Символьный адрес",
    "source_error": "Ошибка источника",
    "source_file": "Исходный файл",
    "source_hash": "Хеш исходного файла",
    "source_url": "URL источника",
    "start_snapshot": "Начальный снимок",
    "started_at": "Дата начала",
    "state_changed_at": "Дата изменения состояния",
    "status": "Статус",
    "stock": "Остаток",
    "storage_key": "Ключ в хранилище",
    "subject": "Тема",
    "subscription": "Подписка",
    "subscription_end": "Окончание подписки",
    "test": "A/B-тест",
    "timezone": "Часовой пояс",
    "title": "Название",
    "token": "Токен",
    "total_atbs": "Всего добавлений в корзину",
    "total_clicks": "Всего кликов",
    "total_cost": "Общие расходы",
    "total_exposure_seconds": "Общее время показа, сек.",
    "total_orders": "Всего заказов",
    "total_views": "Всего показов",
    "entitlement_applied_at": "Начисление доступа",
    "entitlement_revoked_at": "Отзыв доступа",
    "entitlement_seconds": "Начислено секунд доступа",
    "legacy_limits_until": "Прежние лимиты действуют до",
    "transition_minutes": "Переходный период, мин.",
    "updated_at": "Дата изменения",
    "updated_by": "Изменил",
    "user": "Пользователь",
    "user_agent": "User-Agent пользователя",
    "variant": "Вариант",
    "vendor_code": "Артикул продавца",
    "views": "Показы",
    "views_delta": "Изменение показов",
    "visitor_id": "ID посетителя",
    "wb_response": "Ответ Wildberries",
    "workspace": "Рабочий стол",
}


class RussianAdminMixin:
    def _apply_russian_labels(self):
        localize_admin_metadata(self.admin_site)

    def changelist_view(self, request, extra_context=None):
        self._apply_russian_labels()
        return super().changelist_view(request, extra_context)

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        self._apply_russian_labels()
        return super().changeform_view(request, object_id, form_url, extra_context)

    def delete_view(self, request, object_id, extra_context=None):
        self._apply_russian_labels()
        return super().delete_view(request, object_id, extra_context)

    def history_view(self, request, object_id, extra_context=None):
        self._apply_russian_labels()
        return super().history_view(request, object_id, extra_context)

    def get_form(self, request, obj=None, change=False, **kwargs):
        self._apply_russian_labels()
        return super().get_form(request, obj, change, **kwargs)


def localize_admin_metadata(site):
    for model in site._registry:
        app_label = model._meta.app_label
        app_name = APP_LABELS.get(app_label)
        if app_name:
            model._meta.app_config.verbose_name = app_name

        model_names = MODEL_LABELS.get(model._meta.label)
        if model_names:
            model._meta.verbose_name, model._meta.verbose_name_plural = model_names

        for field in model._meta.fields:
            field_label = FIELD_LABELS.get(field.name)
            if field_label:
                field.verbose_name = field_label


def install_admin_localization():
    site = admin.site
    if getattr(site, "_glado_russian_localization_installed", False):
        return

    site.site_header = "Администрирование GlaDO"
    site.site_title = "Администрирование GlaDO"
    site.index_title = "Управление сервисом"

    for model, model_admin in tuple(site._registry.items()):
        admin_class = model_admin.__class__
        if issubclass(admin_class, RussianAdminMixin):
            continue
        localized_class = type(
            f"Russian{admin_class.__name__}",
            (RussianAdminMixin, admin_class),
            {"__module__": admin_class.__module__},
        )
        site._registry[model] = localized_class(model, site)

    original_get_app_list = site.get_app_list
    original_each_context = site.each_context

    def get_app_list(localized_site, request, app_label=None):
        localize_admin_metadata(localized_site)
        return original_get_app_list(request, app_label)

    def each_context(localized_site, request):
        localize_admin_metadata(localized_site)
        return original_each_context(request)

    site.get_app_list = MethodType(get_app_list, site)
    site.each_context = MethodType(each_context, site)
    site._glado_russian_localization_installed = True
