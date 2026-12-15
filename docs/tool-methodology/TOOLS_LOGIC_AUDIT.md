# Предметный аудит инструментов GlaDO

Срез: 15.12.2026, Europe/Moscow. Backend и frontend:
`improvement/tools-methodology-20261215`, основания `159edbc1` / `3ca3664`.
Это аудит кода, независимых синтетических примеров и публичных документов.
Реальные кабинеты WB, платежи, рабочие env и БД не изменялись.

Связанные материалы: [рынок и источники](TOOLS_MARKET_MATRIX.md),
[эталоны](TOOLS_REFERENCE_CASES.md), [варианты и стоимость](TOOLS_IMPROVEMENT_OPTIONS.md),
[сохранение ядра](CORE_MODULES_PRESERVATION.md), [проверки и изменения](TOOLS_CHANGELOG.md).

## Пять самостоятельных выводов после исправлений

С = соответствует **проверенным требованиям**; О = ограниченно применим;
Д = нужна доработка; П = польза пока не доказана; Н = не удалось проверить.
С не означает доказанную оптимальность или готовность производства. Н в эксплуатации
означает отсутствие реального WB, тарифов API и process-level стенда, а не отсутствие кода.

| Инструмент | Реализация | Методика | Пригодность решения | Рынок / рабочий процесс | Эксплуатируемость |
| --- | --- | --- | --- | --- | --- |
| Репрайсер | С: точные ограничения payload | О: заданная экономика, спрос фиксирован | О: контролируемый шаг цены | О: нет автоматического stock restoration | Н: WB writes, задержки и поддержка |
| Автобиддер | С: min/max и CPM | О: атрибуция и шум остаются | О: ограничение ставки, не profit optimizer | О: CPC и кластерное управление отсутствуют | Н: Basic capacity и реальные кампании |
| A/B фото | С: rare-event test и stop guards | О: последовательное сравнение | О: исследование, не причинный uplift | О: знакомая ротация, меньше автоматизации | Н: публикация фото / лаг WB |
| Остатки / закупки | С: cover, pack, cash constraints | О: ручной сценарий спроса | О: черновик закупки | О: проще ERP, нет валидированного прогноза | Н: сезонный пилот и поддержка |
| Финансы / юнит | С: aliases, Decimal, revisions | О: estimates отдельно от report basis | О: сверка и сценарии, не полный бухучёт | О: закрытый расчёт конкурента недоступен | Н: реальные выгрузки и счета |
| SEO / позиции | С: schema, depth, meter | О: публичная смешанная выдача | О: ограниченное наблюдение | П: ценность отдельного платного SEO продукта | Н: источник выключен до внешнего cap |
| Карточки / медиа | С: merge, version, gallery | О: у WB нет атомарного CAS | О: безопаснее частичный edit, confirmation вручную | П: выигрыш времени против кабинета WB | Н: реальная очередь и форматы медиа |
| Автоответы | С: fresh check, pending ledger | О: стоп-слова не понимают любой смысл | О: шаблоны для простых отзывов | О: нет генерации и ручного редактора сложного ответа | Н: review volume / human queue |
| Совместная стратегия | С: stock/demand guards, plan state | О: ручные экономические допущения | О: согласованный порядок действий | П: фактическое снижение потерь в пилоте | Н: частичные реальные WB операции |
| Главная / сигналы | С: source, age, successful runs | О: пороги эвристические | О: очередь проверки, не прогноз прибыли | О: нужен цикл полезность → действие | Н: false positives и минуты поддержки |
| Расширение | С: SKU при SPA и URL guard | С: связь по явному SKU | С: переход в контекст товара | П: оплачиваемая ценность сама по себе | О: Chromium MV3; Chrome/Edge live не проверены |
| Общий контекст | С: кабинет в API/query/cache | С: неоднозначность требует выбора | С: не смешивает выбранные KPI | О: полезный связный процесс, пилот нужен | О: старые AuditEvent без кабинета |
| Рабочка | С: scope, comments, money | О: часть исходных показателей неизвестна | С: самостоятельный журнал управления | О: обязательное ядро, оценка удаления запрещена | Н: большие каталоги и реальная рутина |
| Воронка | С: weighted/null/source arithmetic | О: нет валидной органической декомпозиции | С: самостоятельный анализ конверсий | О: обязательное ядро, оценка удаления запрещена | Н: реальная полнота источников |

## Общие правила данных и денег

Область — разрешённый workspace → WB token → nmID → период. Одинаковый nmID
в двух кабинетах не делает себестоимость, рекламу или комментарии общими.
Дата дневных рядов — дата WB в принятом MSK контексте; актуальность snapshot
проверяется по timezone-aware captured_at. Сравнение периодов фильтрует один token
в обоих периодах. API read с неизвестным результатом не равен нулю.

Денежные дневные поля теперь Decimal(18,2). Расход SKU берётся из `nms[].sum`
статистики кампаний, рекламная сумма заказов из `sum_price`. Движение денег
кампании не распределяется по SKU пропорционально показам. Пример 12,34 ₽
против прежних 100 ₽ — в отдельном [воспроизведении](evidence/money-source-after.json).
Старые ряды помечены `legacy_unverified`; миграция не возвращает потерянные копейки.

Для отношений нужны известные числитель и положительный знаменатель.
`CTR=clicks/views`, `CR1=baskets/card openings`, `CR2=orders/baskets`,
`CPC=ad_cost/ad_clicks`, `CPO=ad_cost/ad_orders`, `CPM=1000*ad_cost/ad_views`.
Проценты умножаются на 100. Итоговое отношение считается из сумм абсолютных
величин, не из среднего процентов. DRR по общим заказам, рекламным заказам
и выкупам — разные базы. Открытия карточки не являются общими показами.

Состояния preview/accepted/pending/confirmed/unknown различаются. Для операций
цены/ставки сохраняются подготовленные значения и сверяется WB confirmation.
Unknown write не отправляется повторно вслепую. Дополнительно исправлена
ошибка возврата upgrade при одинаковых timestamp оплаченного продления:
порядок прав берётся из сериализованного SubscriptionChange, не часов/порядка quote.

## 1. Репрайсер

Задача: небольшой WB продавец ежедневно задаёт коридор или следующий шаг цены,
затем подтверждает отправку. Обещание «целевая маржа» означает расчёт при заданных
расходах; роста спроса или прибыли функция не доказывает.

Цепочка: `src/pages/RepricerTool.jsx` → frontend API → `price_tools/services.py`
(`fetch_wb_prices_api_rows`, `decide_reprice`, `run_repricer_rule`, `upload_reprice_task`)
→ RepricerArticleRule/Log/Upload → Prices API → проверка загрузки; scheduler в `tasks.py`.
DOM показывает покупательскую цену своего продавца; он не является ценой конкурента.
Изменяются целочисленная базовая цена продавца и скидка продавца, не СПП/кошелёк.

Входы: свежая подтверждённая Prices API цена, скидка, min/max, max change,
step, minimum_profit; расходы кабинета и дата себестоимости. Различающиеся цены
размеров требуют отдельного ручного управления. NaN/Inf/нечисловые ограничения
отклоняются. Стратегии: corridor, raise_to_max, target_margin.
`profit=p*(1-(tax+commission)/100)-fixed`,
`p_margin=fixed/(1-variable_rate-target_margin)`. Знаменатель ≤0 блокирует.
После округления **точная отправляемая цена** должна удовлетворять пересечению
min/max, max change и minimum_profit. Пустое пересечение → skipped, без записи WB.

Цель маржи мягкая при ограничении шага: 700→770 ₽ при затратах 500 и ставках
20% даёт 116 ₽ прибыли и 15,06% маржи; новая метка прямо говорит, что 20% ещё
не достигнуты. Minimum_profit остаётся жёсткой границей. Нулевая подтверждённая
себестоимость допустима; неизвестная себестоимость не ноль. Нет оценки эластичности,
реакции на акции или восстановления прежней цены после stockout. Shared guard
опционален для отдельных старых правил; joint plan проверяет stock всегда при росте спроса.
Смена вручную/конкурирующая запись обнаруживается guards/confirmation, но CAS WB нет.

Вывод: сохранить как объяснимое управление ограничениями. Не обещать оптимизацию
конкурентов/прибыли. Доказательства: `price_tools/test_methodology.py`, существующие
rollback/source tests и independent exact-constraints case. Полевой cooldown,
колебания и преимущество против ручной WB цены остаются измерить.

## 2. Автобиддер

Задача: рекламодатель задаёт предел ставки и риск расходов для ограниченного набора
SKU/кампаний. Результат — hold/повысить/снизить с объяснением, preview и подтверждением.
`AutobidderTool.jsx` → promotion API → `promotion_tools/services.py`
(`fetch_campaign_states`, `calculate_bid`, `prepare_autobidder_rule`, `build_bid_payload`)
→ Rule/Log/Run → v3 bids/confirmation. Одно решение относится к campaign+SKU+placement.

Входы: actual bid, явный `payment_type=cpm`, official min, seller max, min_views,
clicks/spend thresholds, выбранный период и задержанные ad orders. Ставка — RUB/1000
показов, payload — копейки; CPC/CPO в метриках не меняют единицу ставки.
CPC и неизвестный тип сейчас manual-only. Combined не подменяется search/recs.
Нет показов → hold даже при min_views=0; нет заказов → CPO unknown.
Official min > seller max или неизвестный min при требуемом изменении → отказ.
Payload повторно проверяет границы перед ×100.

Целевые CPC/CPO — эвристики управления ставкой по прошлому, не causal profit.
Общие продажи не заменяют ad orders; выкупы и отмены могут запаздывать.
Защитный порог бюджета 95% и pause снижают риск, но не гарантируют жёсткий лимит
денег при задержке статистики WB. Нужен также бюджет в WB. Пауза имеет приоритет.
Shared strategy ограничивает дефицит/прибыль; standalone rule без opt-in guard
не становится автоматически stock optimizer.

Вывод: оставить ограниченное CPM управление; CPC/позиционную оптимизацию не имитировать.
Доказательства: `promotion_tools/test_methodology.py`, campaign separation,
fractional kopecks, budget pause и rollback tests. Проверить реальные min bids,
частоту Basic и длительность ошибок в пилоте, без обещания роста прибыли.

## 3. A/B фотографий

Задача: владелец SKU сравнивает фото за заранее выбранные циклы. Это последовательная
ротация общей карточки во времени; нет рандомизации посетителей, независимость
событий не подтверждена. UI сохраняет это ограничение.
`ABTestsTool.jsx` → AB API → `ab_tests/services.py` (gallery/rotation,
`build_test_comparison`, `two_proportion_p_value`) и `statistical_comparison.py`
→ ABTest/variants/intervals/logs → Content/Promotion API.

Входы: исходная галерея, проверенный media URL/file, статистика конкретного SKU и
периода, views/clicks/atbs, число запланированных циклов. Основная метрика сравнения
в коде — cart_rate=atbs/views; CTR=clicks/views и CR1=atbs/clicks дополнительные.
Нормальная аппроксимация только при expected cells≥5, иначе двухсторонний Fisher;
нецелые/невозможные counts и слишком дорогая exact задача дают unavailable.
Holm применяется ко всем парам. Промежуточный просмотр, исключение варианта и
неравная экспозиция не создают победителя. 0/10000 против 4/10000 даёт p≈0,125.

Нужны завершённый план, достаточный трафик и balance; «недостаточно данных» нормально.
Цена/ставка/остаток, weekday и лаг фото остаются смешивающими факторами.
Нет обещания MDE/power или причинного прироста продаж. Внешняя смена галереи
блокирует конфликтующее восстановление; failure восстановления требует оператора.
Вывод: исследовательский инструмент с сохранением контроля галереи.
Доказательства: sparse/comparison/rotation tests, independent combinatorial oracle.
Длительность и допустимые media реально на WB пока не подтверждены.

## 4. Остатки, поставки и закупки

Задача: продавец видит остаток по складу/размеру и строит закупочный черновик
на дату поступления/платежа. `Leftovers.jsx` → leftovers API → `views.py`
(turnover), `planning.py` (`purchase_line`, `build_purchase_plan`), `procurement.py`
(orders/scenarios) → Supplier/PurchaseOrder/lines/receipts → экспорт/черновик.
Реальный заказ поставщику автоматически не создаётся во внешней системе.

Источник WB stocks — доступный quantity; резерв, transit, draft incoming не становятся
доступным запасом. Cover=stock/(observed orders/14); без заказов он неизвестен.
Ноль stock при положительных orders означает 0 дней. Среднее за 14 календарных
дней описывает заказы, не спрос без цензуры stockout. Старый needs сохранён и
подписан эвристикой; полноценный planner использует manual daily_demand.

Planner: need=max(0,demand*(lead+review+safety)-stock-confirmed incoming in horizon);
MOQ и pack округляются вверх, бюджет распределяется детерминированным приоритетом,
покупка никогда не превышает бюджет; показываются shortage_date/unfunded и календарь
платежей. Пример pack12, cost10, budget900 →84 штуки/840 ₽, ещё 36 не профинансированы.
Просроченная плановая поставка не считается прибывшей; receipt отдельно подтверждается.
Возвраты/сезонность/промо/new SKU требуют сценариев и ручного спроса.

Вывод: сохранить сценарное планирование, не объявлять оптимизацией прибыли.
Доказательства: leftovers methodology/planning/procurement tests и budget oracle.
Без истории наличия нет основания обучать прогноз или автоматически закупать.

## 5. Юнит-экономика, финансы и сверка

Задача: собственник проверяет расходы/прибыль SKU и объясняет различие отчёта WB
и банка. `UnitEconomics.jsx` → unit API → `calculations.py`, `services.CostResolver`,
`financial_reports.py`, imports/revisions/reconciliation → cost history/financial rows.
Reports и банковская сверка отделены от оценочных дневных KPI.

Прибыль estimates = buyouts minus historic direct costs, calculated tax/commission,
unit logistics/storage/penalties/acceptance и observed ad cost. Маржа=profit/revenue,
наценка=profit/cost — разные отношения. Report payout уже может включать комиссию:
profit bridge не вычитает её повторно. Нераспределённый расход виден на кабинете,
не исчезает из totals. Возврат использует исходную продажу/себестоимость; возврат
COGS в запас требует подтверждения, иначе unknown. Даты операций и банка различаются.

Импорт сохраняет external row identity и revision, повтор/overlap не удваивает суммы;
изменённая исходная строка требует явного versioned correction. Алиасы storage
сопоставляются по Decimal: 0 против 12,34 — конфликт, blank не стирает другое значение.
Потерянные денежные компоненты не превращаются в полную фактическую прибыль.
Ставка налога товара — ввод продавца; ИП/УСН владельца SaaS не назначается всем клиентам.

Вывод: полезны сверка и видимая неполнота. Не полный бухучёт, не доказанное равенство
MPFINASSIST. Независимый пример даёт 40 ₽; сопоставимый закрытый расчёт сервиса
не получен. Источники и безопасный способ проверки — в market matrix.
Evidence: financial reports/commercial workflows/storage aliases/money source tests.

## 6. SEO, запросы и позиции

Задача: продавец наблюдает место SKU в заданной публичной выдаче и отдельно смотрит
доступные запросы WB. Это не генератор продвижения и не гарантия органического роста.
`SearchSeo.jsx` → search API → `search_tools/services.py` (`_search_page`,
`find_article_rank`, `run_seo_tracking_rule`) → rule/snapshot; официальный query report
имеет отдельный WB source/cache. Destination передаётся, персонализация не контролируется.

Глубина ограничена 1–10 страницами; offset — реально полученное число товаров.
Snapshot хранит дату, destination/depth/examined_results, `rank_scope=observed_public_results`,
`organic_position_verified=False`. Не найдено в N просмотренных результатах — не нулевая
позиция и не отсутствие товара на WB. Неверная JSON schema → error, не not_found.
Каждый HTTP attempt с retry продуктового трекера входит в общую price/search квоту
и бюджет. Diagnostic helper без billing token не выставлен как платный обход API.

Вывод: оставить ограниченное наблюдение; самостоятельная ценность «SEO сервиса»
не доказана. Запросы/периоды/регион должны быть сопоставимы; корреляция с заказами
не доказывает эффект текста. Нет новых AI/платных источников. Evidence: search
methodology tests, real-count offset test, quota tests. Источник по умолчанию
остаётся выключен до подтверждения внешнего billing cap и WB условий.

## 7. Карточки, фотографии и медиа

Задача: оператор правит карточку и галерею, сохраняя исходные поля и историю.
`ProductCards.jsx` → search/update/media APIs → `product_cards/services.py`
(`fetch_product_card`, `card_edit_version`, `update_product_card`, `reorder_product_images`,
`upload_product_media`) → snapshot/media history → Content API/storage.

Вход: selected token/nmID, ожидаемая версия editable fields+gallery, свежая полная
карточка, разрешённые поля, sizes/characteristics/dimensions. Title-only edit теперь
сохраняет brand/vendorCode/sizes/непереданные поля; vendorCode менять нельзя.
Перед записью fresh read, missing/stale version →409. Галерея — точная перестановка
индексов, повтор URL исходной галереи не удаляется. MIME/file и SSRF checks сохраняются.

Ответ WB acceptance асинхронный: возвращается pending_confirmation, UI предлагает
перечитать фактическую карточку. Полного durable confirmation workflow для текстового
edit пока нет; между fresh GET и POST WB возможна внешняя правка. Это остаётся
ограничением метода, хотя большая lost-update ошибка исправлена. Массовое атомарное
редактирование не обещается. Ошибка загрузки/истории не означает успешную публикацию.

Вывод: сохранить guarded edit/history; преимущество времени против кабинета WB
нужно измерить на реальных задачах. Evidence: update safety tests и simulator card
workflow. Fresh reads увеличивают API очередь; Basic ограничения не обходятся.

## 8. Автоответы на отзывы

Задача: сократить повторные ответы на простые хорошие отзывы, передав сложные человеку.
`ReviewsAutoReply.jsx` → feedback API/tasks → `services.process_rule`, `reply_safety.py`
→ FeedbackRule/ReplyLog → GET review → POST answer. Это собственные шаблоны, не AI.

Рейтинг ниже 4/unknown, чувствительная тема/контакты/опасные обещания →manual_review.
Фильтр консервативный, не полная семантическая проверка; русские маркеры и ограниченный
English набор не гарантируют охват всех языков/иронии. Шаблон не исполняет инструкции
из текста отзыва. Перед apply отзыв читается без cache и fingerprint сверяется;
изменение текста/рейтинга или чужой answer отменяет старую отправку.

До POST создаётся sending под lock правила и уникальным pending token+feedback;
daily cap учитывает занятые попытки. Потеря ответа →unknown; worker crash →sending.
Автоповтор запрещён до ручной сверки. Accepted не означает опубликован WB.
История manual_review дедуплицируется по fingerprint; старые sent не удаляются.
Конкурирующие процессы требуют PostgreSQL, SQLite uniqueness доказывает лишь constraint.

Вывод: минимальная автоматизация с handoff в WB; ручная очередь может стоить времени.
Evidence: семь safety tests, daily/template tests и WB simulator transport.
Генерация сложного ответа/персонализация/массовые обещания не добавлялись.

## 9. Совместное управление ценой, рекламой, запасом и прибылью

Задача: владелец SKU готовит согласованный plan вместо независимого снижения цены
и повышения ставки при дефиците. `CommercialStrategy.jsx` → unit/action-plan API →
`strategies.CommercialGuard`, `action_plans.py` (`source_snapshot`, `validate_joint_actions`,
`prepare_plan`, `advance_plan`) → ProductStrategy/JointActionPlan/steps/locks → price/bid writers.

Вход: token/SKU, свежий stock ≤48h, расходы/рекламный бюджет, minimum_profit,
ручной daily_demand, safety, supply date; planned quote version живёт 15min.
14-дневные заказы оставлены как calendar_order_rate, не оценка uncensored demand.
Рост спроса требует ручной положительной оценки. Нулевой/неизвестный/старый stock
блокирует price cut / bid growth в joint plan и без optional strategy.

Plan выполняет шаги по очереди, следующий после confirmation, partial/unknown
сохраняется, retry уже сделанного шага не повторяет WB write. Запрос другого
кабинета/revision/чужой writer отклоняется. Полного atomic rollback двух WB API нет.
Прогноз прибыли использует заданные ставки и прошлый расход, без причинной модели.

Вывод: сохранить guarded coordination как возможное отличие GlaDO. Реальная
экономия и простота для соло-продавца ещё гипотезы. Evidence: stock-demand guards,
commercial workflows (pending/reject/timeout/recovery), strategies tests.

## 10. Главная панель и сигналы

Задача: утром выбрать несколько проверяемых действий. `Dashboard.jsx` →
`workspaces/api.py` (`dashboard_api`, `_summary`), `alerts.py` → snapshots/stats/
AutomationRun → scoped action links/tasks. Показатель всегда имеет quality/source.

Stock alert использует только actual, не future и ≤48h; выводит observed_at,
порог 10 и источник. DRR20% — общая эвристика, не допустимый DRR любого товара.
Legacy allocated spend понижает confidence и не выдаётся за проверенный расход SKU.
Проверка «автоматизация давно не работала» смотрит applied, не preview/error;
новое правило получает отсчёт от created_at, не мгновенную тревогу.

Неизвестный profit не превращается в «возможную прибыль». Низкий stock не гарантирует
stockout без спроса/поставок. При переходе сохраняется cabinet+SKU. Перечень
уведомлений не доказывает, что пользователь их использует или что деньги выросли.
Вывод: сохранить очередь проверки; next step — измерить долю верных/полезных
сигналов и завершённых действий в пилоте. Evidence: signal methodology tests,
API/role tests. Полевая точность и время поддержки не измерены.

## 11. Браузерное расширение

Задача: открыть собственный товар из WB сразу в GlaDO. `browser-extension/content.js`
→ явный product route/query SKU → настроенный GlaDO origin + product deep link;
options.js/manifest хранит origin локально. WB данные/ключи расширение не отправляет.

Раньше кнопка запоминала первый SKU на SPA. Теперь меняется при pushState/popstate/
DOM updates и исчезает вне карточки. Первый data-nm-id в поисковой сетке больше
не угадывается как выбранный товар. Origin разрешает HTTPS или loopback HTTP,
не credentials/опасные схемы. Контекст кабинета при неоднозначном SKU выбирается в GlaDO.

Вывод: корректный лёгкий переход, не конкурент внешней market analytics extension.
Доказательства:3 JSDOM tests и настоящее Chromium MV3 сравнение baseline/current
на синтетической WB странице, [artifact](evidence/extension-context.json).
Chrome/Edge store installation, live WB layout и платная ценность не проверены.
Поддержка DOM/SPA изменений остаётся, оплачиваемых API/browser серверных запросов нет.

## 12. Общий контекст между инструментами

Задача: перейти из сигнала в SKU, экономику, журнал или действие того же кабинета.
`api/client.js`, `api/query.ts`, `ProductDetail.jsx`, page links →
`frontend_api.py`, `workspaces/api.product_detail_api` → allowed tokens/catalog/stats.
Query key включает token и resultCacheScope; выбранный workspace задаёт доступ.

Ранее detail и core statistics могли смешивать одинаковый SKU двух кабинетов.
Теперь snapshots/KPI/comments фильтруют явный token. При неоднозначности API требует
выбор (core409), UI detail скрывает смешанные текущие KPI/actions до выбора.
Totals рабочего пространства допустимы только как явный агрегат, не один SKU.
Старые AuditEvent не имеют cabinet field: timeline отмечен историей workspace,
не переатрибутирован задним числом. Settings/comment/plan не переносятся между token.

Вывод: проверенные требования контекста выполнены; полнота старой исторической
атрибуции ограничена схемой. Evidence: scoped product/comment/statistics tests,
cross-cabinet plan tests, viewer/foreign-cabinet simulator cases.
Следующее усиление — атрибуция новых событий с сохранением старого архива.

## 13. Рабочка — самостоятельное защищённое ядро

Задача: ежедневная рабочая таблица SKU с днями, рекламой, выкупами, расходами,
экономикой и комментариями; продавец сопоставляет действия и факты.
`Rabochka.jsx` → rabochka/comments API (`frontend_api.py`) →
`statistics_app.views.prepare_statistics_data`, `metric_formulas`, economics → Statics.

Сохранены период, товары, показ/скрытие метрик, раскрытие строк/разрезы, комментарии,
связи с товарами и история. Добавлен явный cabinet selector, не смена назначения.
Общие показатели/органика остаются unknown, рекламные поля отдельно. Пропущенный
день не ноль; quality поясняет completeness. День только с выкупом не исчезает
из синхронизации. Деньги в копейках, старое происхождение расходов видно.

Исторический комментарий принадлежит token+SKU+date. Неоднозначный SKU нельзя
массово подписать одним комментарием для разных кабинетов. Legacy storage keys
настроек сохранены. Вывод: сохранить/усиливать, без вариантов удаления и замены.
Реальные большие таблицы/порядок ежедневных действий требуют UX пилота.
Evidence и миграционный план — [CORE_MODULES_PRESERVATION](CORE_MODULES_PRESERVATION.md).

## 14. Воронка — самостоятельное защищённое ядро

Задача: разложить путь от рекламного показа/открытия карточки до корзины, заказа,
выкупа и сравнить периоды/товары. `Statistics.jsx` → statistics API →
`prepare_statistics_data` / `calculate_detailed_metrics` / shared formulas → Statics/cache.

Сохранены самостоятельный маршрут, comparison periods, разрезы all/search/rack,
настройки столбцов, totals и export. CTR/CR и цены пересчитываются из сумм;
нет среднего CTR строк. Нулевой denominator →unknown, не 0% успеха.
Нет основания считать organic=total-ad или относить общую выручку одновременно
к search/rack. Эти поля unknown, useful cuts остаются.

Исторические AYK/APK определяются legacy campaign grouping, не доказанным фактическим
placement каждого показа. Их нельзя продавать как точную органику/placement revenue.
Новый источник SKU расхода не исправляет автоматически старую атрибуцию.
Cache v5 сохраняет quality; generation каждого владельца рядов обновляется при
изменении/удалении комментария на любом cache backend, включая LocMem. Смешанный
агрегат также меняет key при обновлении любого из его владельцев. Оба comparison
периода ограничены выбранным кабинетом.
Вывод: сохранить структуру и понятность неизвестного, добавить новые источники только
после проверки семантики. Evidence: weighted/null/gap/cache/scope tests и frontend
statistics/export regression. Реальная полнота воронки WB остаётся отдельной проверкой.
