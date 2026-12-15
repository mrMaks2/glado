# Рабочка и воронка: сохранение самостоятельного ядра

Обязательное ограничение владельца от 15.12.2026: оба инструмента остаются.
Удаление, замена конкурентным сервисом, объединение с потерей сценария и смена
назначения не рассматривались. Общие формулы и источник данных не делают их
одним пользовательским модулем.

## Что сохранено и что исправлено

| Свойство | Рабочка `/rabochka` | Воронка `/statistics` |
| --- | --- | --- |
| Назначение | Дневная рабочая таблица SKU, наблюдения/заметки и контроль действий | Анализ этапов/конверсий и сравнение периодов |
| Самостоятельный UI | `src/pages/Rabochka.jsx`, собственные форма/результат/комментарии | `src/pages/Statistics.jsx`, собственные форма/таблица/comparison/export |
| Входные разрезы | Один/несколько SKU, период, явный кабинет | SKU и/или кабинет, основной/сравнительный период |
| Полезные срезы | Дни, товар, all/search/rack, реклама/заказы/выкупы/экономика | all/search/rack, этапы/отношения, SKU/day/period totals |
| Настройки | Reload cache `daily-analytics` и сохранённая form/result; прежние ключи не удалены | `statistics` result cache и `glado.statistics.hidden-columns.v1`; скрытые столбцы/comparison сохранены |
| История | Statics rows/comments и прошлые даты сохранены; байаут-only день не выброшен | Те же ряды, comparison и exports; происхождение старых значений не переписано |
| Основные действия | Получить таблицу, добавить/удалить комментарий, видеть динамику | Получить, сравнить, настроить столбцы, экспортировать |
| Scope исправление | Comment token+SKU+date; selected cabinet идёт через form/API | Token применяется и при article filter, в обоих периодах; action link сохраняет cabinet |
| Денежное исправление | PerSKU spend вместо распределения cash; Decimal копейки | Тот же источник/точность, weighted ratios, нет ложной placement revenue |
| Quality исправление | Пропуски дат/unknown видны, не добавлены нулевые дни | Null denominator, unavailable organic/impressions, quality не теряется в cache |
| Cache после комментария | Add/delete сразу меняет generation, stale result не возвращается даже в LocMem | Общий агрегат зависит от generations всех владельцев исходных рядов |

При одинаковом SKU в нескольких кабинетах без выбора server возвращает 409
`cabinet_required`. Это исправление неоднозначности, не отказ от многоартикульной
Рабочки. После выбора кабинет ограничивает все запрошенные SKU; каталог/права
workspace сохраняются. Кабинет не может быть выбран из чужой области доступа.

Для воронки устранено прежнее ложное ограничение «article или token, но не оба»
на уровне фронтенда/ссылок: теперь можно выбрать SKU **в конкретном кабинете**.
Настройки/история от этого не очищаются. При reload first restore сохранённой формы
имеет приоритет; последующая смена глобального кабинета обновляет контекст.
Начальные cabinet/SKU берутся из URL при создании App state: поздняя гидратация
не сбрасывает восстановленный результат Рабочки после перезагрузки.
Эффект синхронизации реагирует только на действительно изменившиеся фильтры:
повтор эффекта в StrictMode сохраняет cached result и вручную выбранные даты.
Для Рабочки и воронки это закреплено отдельными frontend regressions.

## Семантика, которую нельзя потерять

Частные AYK/APK срезы оставлены; текущая legacy классификация кампании не доказывает
реальное место каждого показа. Поэтому отсутствующие placement revenue/organic
поля показаны неизвестными. Удалять полезный срез целиком для сокрытия этой проблемы
неправильно. Новые поля источника могут появляться только после проверки контракта.

Общие показы недоступны: card openings не становятся total impressions.
Деноминатор 0/unknown →null, CTR итогов=сумма clicks/сумма views. Неизвестный день
не входит как нулевая продажа. Период может иметь observed-row totals, но quality
обязательно сообщает неполноту. Расход старых рядов `legacy_unverified` нельзя
автоматически считать фактом для прибыльного роста ставки/учёта рекламных расходов
репрайсера; требуется обновление из доступного источника.

Комментарии и настройки не являются алгоритмическими расходниками. При смене
версии кэша сбрасывается вычисленный cache, а не Statics/comments/local settings.
Новый cache v5 использует owner generations, созданные через get_or_set: потеря
generation из кэша не возвращает старый начальный ключ и старые комментарии.
Инвалидация не очищает чужой cache целиком; старые значения доживают свой TTL.
Старый workspace AuditEvent без token не переатрибутируется кабинету: его UI
прямо называет общим событием пространства.

## Миграция и данные

Подготовлена `statistics_app/migrations/0005_statics_ad_spend_source_alter_statics_adv_expenses_and_more.py`:
добавляет source default `legacy_unverified`, пять Integer money полей меняет на
Decimal(18,2). Даты, SKU/token, comments, primary keys и количество исторических
рядов не удаляются. Старые целые числа сохраняются как x.00; потерянные ранее
копейки и ошибочную атрибуцию миграция восстановить не может.

Новые синхронизации используют только actual perSKU `sum`/`sum_price`, сохраняют
покупки с дробной ценой; отсутствие ожидаемой кампании не выдаётся за нулевой spend.
Историю не пересчитывали придуманными данными и рабочую БД не открывали.
Replay по реальному источнику возможен только в доступном retention окне после
отдельного разрешения на согласованную базу/источник.

Для production применения: подготовить backup/restore, применить на копии PG,
проверить row count, comments/token identity, min/max/sum известных money, source
distribution, затем согласовать production шаг. Текущие проверки проходили на
изолированной SQLite и WB simulator с копией **только simulator DB**.
PG type rewrite/locking/duration/rollback пока не измерены. Откат типа обратно в
integer после появления копеек теряет точность: обычное обновление кода назад
без схемного downgrade предпочтительнее; destructive downgrade не выполнять.

## Регрессионные доказательства

| Сценарий | Oracle / проверка | Фактическое подтверждение |
| --- | --- | --- |
| Multi-cabinet sameSKU | A2 orders, B7; selectedA→2, comment толькоA | `statistics_app.test_methodology` |
| Дневные значения/история | Comment и search/rack остаются после cache hit | `test_missing_dates_and_quality_survive_cache_hit` |
| Комментарий после cache hit | Add→новый текст; delete→пусто, даже после eviction generation | `test_comment_write_and_delete_invalidate_cached_worksheet` |
| Несколько владельцев рядов | Комментарий второго владельца инвалидирует общий агрегат | `test_aggregate_cache_invalidation_tracks_all_row_owners` |
| Weighted totals |10/100 +9/900 →19/1000=1.9% | `test_aggregate_rates_use_summed_counts_not_average_of_daily_percentages` |
| Incomplete period |2 requested dates,1 source date→missing, не fabricated0 | Та же core suite |
| Отсутствующая атрибуция | All ad revenue400, total1000; search/rack unknown | `test_placement_never_borrows_total_revenue_daily_or_aggregate` |
| Money precision/source |12.34 в SKU vs100 allocated; пять Decimal round trips | `statistics_app.test_money_sources`, money reference script |
| Ссылки/форма | Article+cabinet вместе до frontend submit/server filter | `productActions.test.js`, `Statistics.test.jsx`, core API tests |
| Desktop/mobile жизненный цикл | Воронка с hidden product_name →Рабочка→comment→reload; настройка воронки остаётся | Новый `e2e-wb-sim/project.spec.js` сценарий; итоговый результат в changelog |

Все предметные кейсы и способ повторения — в [TOOLS_REFERENCE_CASES](TOOLS_REFERENCE_CASES.md).
Текущий источник/сквозной тест не доказывает полноту реальной WB воронки или UX
большого каталога. Это остаётся пилотной проверкой, без изменения обязательства
сохранить оба модуля.
