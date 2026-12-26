# Матрица коммерческих сценариев

Дополнение предметного этапа 15.12.2026: [14 отдельных паспортов и пять выводов](../tool-methodology/TOOLS_LOGIC_AUDIT.md),
[70 классов контрольных примеров](../tool-methodology/TOOLS_REFERENCE_CASES.md),
[варианты/стоимость](../tool-methodology/TOOLS_IMPROVEMENT_OPTIONS.md).
Последние результаты и ограничения находятся в [TOOLS_CHANGELOG](../tool-methodology/TOOLS_CHANGELOG.md).

Срез 15.12.2026. «Локально» означает синтетические данные и WB-симулятор.
Стоимость — драйвер модели, а не фактический счёт поставщика.

| Обещание / сценарий | Данные | Backend | Frontend | Права | Проверка | Эксплуатационное доказательство / остаток | Стоимость |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Конечные цены и квоты | Версия каталога, legacy_limits_until | accounts/plans, entitlements, payments/profile | Home, Payments, ResourceUsage, plans.json | Выбранный billing owner | sync_plan_catalog --check; Home/ResourceUsage; commercial E2E | Старые оплаченные лимиты сохраняются до конца периода; история 730 только накопленная | SKU, кабинет, история, попытки, поддержка в модели |
| Оплата даёт период один раз | Payment, PaymentNotification, SubscriptionChange | payments/services, webhook, 0005/0006 | Payments, reconciliation_reason | Владелец, подписанный webhook, terminal/amount | payments/tests, test_webhook_contract | SQLite прошёл; 4 гонки требуют PostgreSQL, банк sandbox не проверен | Комиссия, возвраты, УСН/взносы; реальные условия банка неизвестны |
| Возврат не создаёт доступ повторно | applied/revoked markers, entitlement_seconds | apply_refund, activate_subscription | Статус платежа и сверки | Подписанное событие | Full/partial refund + repeated/late CONFIRMED, renewal/upgrade tests | Неоднозначный partial Amount уходит на сверку; contract flag по умолчанию пуст | Возврат и невозвратная комиссия отдельно |
| Членство не переносит чужой тариф | WorkspaceMembership, token billing owner | accounts/entitlements, api_tokens, catalog, rules | Контекст кабинета и billing 403 | Selected workspace, owner/admin/viewer | test_workspace_entitlements; viewer E2E; foreign cabinet E2E | Один billing owner пока одна подписка; не отдельные счета организаций | Кабинеты/участники конечны |
| Недоступные показы не превращаются в ноль | total_views=None, quality flags | statistics/tasks, views; workspaces/api | Statistics quality banner | Область выбранного кабинета | test_impression_quality + E2E | Нет источника общих показов/органической атрибуции; прошлые значения не считаются достоверными | API, история/диск; неизвестный WB API fee |
| Хранение распознаётся и сверяется | Decimal paidStorage/storageFee aliases | financial_reports, imports/revisions | UnitEconomics preview/reconciliation | Ограниченный кабинет | test_storage_aliases; import and procurement E2E | Не доказана универсальная поддержка всех файлов WB; реальный пилот нужен | Импорт, хранение, ручной разбор исключений |
| Цена/реклама изменяются с подтверждением | JointActionPlan, snapshots, confirmed state | unit_economics, price/promotion tools, v3 adapter | Plan preview/pending/applied | Manage capability + повторная проверка | E2E async price and bid; existing failure suites; campaign v3 unit tests | Реальные WB write не выполнялись; continuation v3 отклоняется | API requests, worker time; Basic capacity ограничена |
| Публичный источник не тратит без резерва | Reservation, ExternalBudget | accounts/usage, DOM boundary, recovery task | Квота, причина остановки; operator costs | Token billing owner, operator superuser | test_usage, cost_report, commercial E2E | По умолчанию выключен; байты не измерены и внешний cap не подтверждён | 20 ₽ резерв/попытку, 10/30 попыток/цикл; тариф провайдера — допущение |
| Подключение → первая польза | Existing token sync, AuditEvent, ProductJourneyEvent | journey_api, synchronization services | Existing onboarding, reports, checkout_opened | Authenticated scoped workspace | Backend suites, login/report E2E; journey dedup tests | Не весь путь измерен автоматически; email delivery и реальные конверсии требуют пилота | Почта, trial, support minutes |
| Безопасное обновление и восстановление | Images, migrations, backup checksums | safe compose harness, config checks | Совместимый catalog/version | Isolated project/database guard | compose --check-config прошёл | Реальные Redis/Celery/PostgreSQL/restore не запущены: daemon недоступен | Hosting, offsite storage; RPO/RTO пока цели |
| Токены доступны только владельцам | EncryptedCharField, token_hash | strict rotate_token_encryption | Ключи никогда не выдаются UI | Maintenance + exact DB guard | 7 tests: fail closed, rollback, old-key removal | ОТКРЫТ P0: ключ используется в локальных env; нужна ротация с отдельным разрешением | Окно обслуживания, аудит копий/доступов |
| Мобильный тариф читается с 360 px | Реальный payments/profile в симуляторе | Same API | Responsive cards/table; loading state | Owner and viewer | Desktop/mobile Chromium, overflow assertion, screenshots | Local vitals ≠ field data; INP не измерен, полная a11y/темная тема ещё не сертифицированы | Ограниченные статические артефакты |

Дополнительные критерии предметного этапа:

| Сценарий | Исправление / проверка | Остаток / стоимость |
| --- | --- | --- |
| Деньги SKU не распределены из cash кампании | nms.sum/sum_price, source, Decimal; money-source before/after, round trips, guards | Старые суммы legacy_unverified; PG migration/реальный replay не выполнены. Те же fullstats, storage delta измерить |
| Рабочка и воронка сохранены отдельно | Два маршрута/формы, cabinet comments, weighted/null metrics; Core API + desktop/mobile preservation case | Органическая/placement атрибуция unknown, смысл не подменён. Общие ряды не считать дважды |
| Ошибка источника не создаёт рекомендацию | CPM bounds, Fisher, card version/merge, reply pending, search quota; independent/named cases | WB CAS отсутствует; review PG race/реальные лаги не подтверждены. Дополнительные fresh GET, search в общей квоте |

Полнота функционального каталога не означает готовность любого сочетания функций.
SEO, A/B, отзывы, карточки и закупки покрываются существующими наборами тестов;
статистическая значимость конкретного реального A/B и точность прогноза закупки
требуют реальных наблюдений. Ни один синтетический тест не доказывает рост прибыли.
