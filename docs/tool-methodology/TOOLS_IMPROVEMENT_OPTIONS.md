# Варианты улучшения и цена решения

Срез 15.12.2026. Часы ниже — предварительная оценка инженерной трудоёмкости,
не счёт и не измеренное время этой сессии. Стоимость часа владельцу не назначается:
его доход — остаток после расходов бизнеса; личные вложения не предполагаются.
Счетов нет. Действующая модель расходов и неизвестная WB fee сохраняются в
[PRICING_AND_COSTS](../commercial/PRICING_AND_COSTS.md).

М — минимальное исправление; У — усиление сценария; О — отличающийся подход,
только где есть содержательная гипотеза. Вариант М уже внедрён в этой ветке.
Оценки У/О — будущая работа, не молчаливо включённая в текущий релиз.

## Выбор по каждому инструменту

| Инструмент | М: проблема → логика и пример до/после; часы | У: дальнейший вариант, польза/данные; часы | О: отдельная гипотеза, когда оправдана; часы | Рекомендация и граница доказательств |
| --- | --- | --- | --- | --- |
| Репрайсер | Разные size prices/нечисловые деньги, ложное достижение маржи → блок/finite check/goal flag;700→770 с 15,06% вместо обещания 20%;4–8 ч | Stock threshold + hysteresis + сохранённая baseline price + confirmation восстановления; нужен fresh stock/price,12–24 ч | Объяснимый price scenario без автозаписи: допустимый коридор и чувствительность расходов,8–16 ч | М сейчас. У только после запроса пилота; эластичность/«максимум прибыли» не доказаны |
| Автобиддер | Min180/max120 →block, payload bounds/kopecks, CPM-only, unknown ratios;6–12 ч | Отдельный CPC adapter + campaign compatibility + delayed attribution window,16–32 ч | Пользовательский risk ledger по total exposure и явным stop условиям,12–24 ч | М и ограниченный CPM. У требует официального тестового CPC источника, не копировать AI/позиционные обещания |
| A/B | Ложная значимость 0 vs4 →exact p≈.125, planned stop сохраняется;6–12 ч | Недельные блоки, predeclared useful effect/power и журнал price/bid/stock confounders;12–24 ч | Дешёвый исследовательский протокол «какое фото проверять дальше» с экспортом сырых интервалов,8–16 ч | М + честное sequential. У не превращает WB ротацию в visitor-randomized test |
| Остатки/закупки | Cover0 без orders →unknown; calendar orders/legacy needs подписаны эвристикой;2–5 ч | Подключить доступную W4 stock history, availability mask и сценарии сезонности,16–32 ч | Supplier risk/cash сценарии из уже подтверждённых receipts,12–24 ч | М и существующий planner. Прогноз только после достаточной истории; автоматических закупок нет |
| Финансы | Противоречивые storage aliases0/12.34 →отказ, source spend/Decimal вместо allocations/truncation;8–16 ч вместе с core | Обезличенный совместимый report pack и component bridge against bank/F1,12–24 ч | Интервал прибыли при явно заданных неизвестных расходах,8–16 ч | М/сверка. У при наличии реальных файлов, не обещать универсальный бухучёт |
| SEO/позиции | Schema error→error вместо not_found, bounded rank/attempt meter;4–8 ч | Хранить измерительный профиль destination/time/depth, повторяемые замеры/сопоставимость,8–16 ч | Связать собственные query reports с ручным планом релевантных правок и post-check,12–24 ч | М; публичный источник off до cap. Нет оснований добавлять генерацию текста/частый polling |
| Карточки/медиа | Title-only теряет fields →merge+version/fresh GET; gallery indexes →bijective;6–12 ч | Durable pending→readback→confirmed/rejected workflow, ограниченная очередь poll;12–24 ч | Пакетное dry-run сравнение полей с явным частичным результатом по SKU,16–32 ч | М сейчас. У сильнее косметики, но требует WB lag/Basic capacity; CAS всё равно нет |
| Автоответы | Негатив/чувствительные темы→manual, source fingerprint; timeout→unknown no retry;10–20 ч | Внутренняя ручная очередь review/edit/approve с fresh recheck,12–24 ч | Opt-in генерация только черновика после измерения human queue,24–48 ч + платный inference | М без AI платы. У после объёма пилота; О пока не рекомендуется |
| Общая стратегия | Calendar rate→manual demand; no/zero stock blocks growth even without delivery;4–8 ч | Единый экран последствий/зависимостей, dated sources, operator reconciliation partial plans,12–24 ч | Сравнить 2–3 ручных сценария price/ad/stock с диапазонами,16–32 ч | М. У — приоритет после внешних money gates; causal uplift не обещать |
| Главная/сигналы | Stale/future/estimated stock и preview-success →проверяемый source/age/applied;4–8 ч | Настройки порогов по SKU/экономике + dismiss reason/false-positive feedback,8–16 ч | Ограниченный daily action digest с журналом завершения и временем пользователя,8–16 ч | М; У после измерения полезности. Нет доказанного optimum DRR20/stock10 |
| Расширение | SPA старый SKU→актуальная ссылка/удаление, unsafe origin guard;3–6 ч | Ручной кабинет/магазин и status connected в popup,6–12 ч | Не требуется новая переработка без факта использования | Сохранить лёгкую утилиту. Не конкурировать с внешней market analytics без данных/бюджета |
| Общий контекст | Смешение sameSKU и потеря token→explicit scope/cache/form/link,6–12 ч | Cabinet_id у новых AuditEvent, фильтры с separate legacy timeline,8–16 ч | Не требуется отдельный «умный» слой; сначала полнота атрибуции | М. Старую историю не переатрибутировать выдуманным token |
| Рабочка | Lost scope/деньги/gaps→cabinet comments,Decimal,quality без потери таблицы;8–16 ч общие с funnel | Возраст/происхождение каждой группы, сохранённый персональный daily view и важные строки,12–24 ч | Личный журнал «действие→наблюдение» без обещания causal attribution,12–24 ч | Сохранить самостоятельный модуль; М сейчас, У по задачам пилота; удаление/замена исключены |
| Воронка | Неверная placement revenue/averaged rates/zero unknown→shared formulas/null/weighted;8–16 ч общие с worksheet | Источники и лаг каждой ступени, экспорт с quality/definition,12–24 ч | Сравнение заранее зафиксированных периодов с confounder notes,8–16 ч | Сохранить модуль/срезы/comparison/export; новые organic данные только с валидной атрибуцией |

Часы не суммировать механически: money/core/context изменения общие. Ориентир
следующего компактного пакета после gates —40–80 ч (pending карточек + manual replies
queue + event scope + telemetry), затем отдельная оценка. Полный каталог У/О —
многомесячный backlog для одного владельца, не обещание текущего тарифа.

## Эксплуатация, API, прокси и поддержка

Все суммы — предельные резервы/допущения, не счета и не реальные расходы.
Новых платных провайдеров, генерации или постоянных browser jobs не добавлено.
Для У/О нельзя считать неизвестную WB fee нулём: до включения получить квоту/цену,
измерить requests/latency/bytes и пересчитать модель.

| Инструмент | Дельта М / внешние запросы | Прокси / browser / storage | Поддержка и риск; что считать в У |
| --- | --- | --- | --- |
| Репрайсер | Проверки size/finite/goal локальные; Prices reads по прежнему контракту | Дополнительных DOM pages0; существующие попытки в shared quota | Разбор blocked constraints; restoration потребует свежих GET и pending state |
| Автобиддер | Локальные bounds; не добавлена частота WB polls | Proxy0; небольшой log metadata | CPC manual handoff; нельзя обещать refund за «неоптимальный» bid |
| A/B | Local exact≤10000 таблиц на пару, без SciPy/AI | Новых HTTP0; bounded CPU, intervals/history прежние | Разъяснение insufficient/causal; У требует confounder reads/хранения |
| Остатки/закупки | Null turnover/labels локальные; planner без WB writes | Proxy0; existing official reads/order history | Ручной спрос и поставщик — ответственность сценария; У история запасов добавит official reads |
| Финансы | Импорт/aliases локально; существующий fullstats даёт perSKU сумму | Proxy0; Decimal/source увеличивают строку, без новых источников | Разбор неизвестных costs/report versions; нельзя продавать estimate как бухгалтерию |
| SEO | Каждый search HTTP attempt, включая retry, теперь резервируется | Общая quota10/30 attempts за 30 дней, резерв 20 ₽ каждый; browser0 для HTTP search | 3pages×до 3attempts=до 9credits/180 ₽ резерва за query. Max depth10 не гарантирует остаток quota |
| Карточки/медиа | +1 fresh GET перед edit; explicit reload тоже fresh; gallery fresh | Proxy0; media retention прежний, новых копий из М нет | Basic может ограничить частоту; У polling capped после WB quote, pending не скрывать |
| Автоответы | +1 fresh review GET перед apply против готового preview; daily cap/ledger | Proxy0; fingerprint/status storage; inference0 ₽ | Manual/unknown queue требует минут владельца; stopwords не устраняют репутационный риск |
| Общая стратегия | Guard использует текущие sources; manual demand безAPI | Proxy0; existing source hash/steps | Разбор partial/unknown; будущие сценарии локальные, подтверждение пишет через прежние API |
| Главная | Existing snapshots/queries, freshness check локально | Proxy0; не добавлен polling WB | Частота false positives/повторных действий ещё не измерена |
| Расширение | Серверных запросов 0 до перехода в обычную страницу | Proxy/browser server0, локальный visible timer1s/debounce | DOM/SPA changes; не обещать поддержку всех браузеров по Chromium proof |
| Контекст | Token в filter/key/link, без дополнительных WB calls | Proxy0; query cache разделён по account/token | Неверные ожидания о legacy timeline; У добавит FK/index новых событий |
| Рабочка | Decimal/source и cache metadata, без новых HTTP | Оценка logical delta64B/row:500SKU×365≈11.68MB/год; не замер PG | Качество ряда/источника, не ручное исправление цифр без источника |
| Воронка | Общие formulas/source/cache; те же daily reads | Для 1500SKU×730×64≈70.08MB/2 года логической дельты; индексы/PG overhead отдельно | Большие таблицы и export нужно нагрузочно измерить, не обещать 1000 клиентов |

64B — консервативная плановая оценка, не измерение физической строки PostgreSQL.
У core деньги хранятся в тех же рядах, overhead не считать дважды в сумме двух модулей.
Нужны фактические bytes/RSS/retention/backup measurements до массового запуска.

Manual-review журнал отзывов не удаляет историю автоматически: fingerprint
дедуплицирует неизменившийся отзыв, но новые/изменённые отзывы добавляют строки.
Жёсткий общий storage cap и фактический рост этой очереди пока не измерены.
До увеличения клиентской базы включить её bytes/число строк и минуты разбора
в capacity gate; не считать dedup доказательством постоянного размера хранения.

## Тарифы и приоритет

Цены 1290/2490 ₽ на 30 дней не повышены. Paid features не переименованы в безлимитные.
SEO делит существующие 10/30 public attempts с price pages; каждая попытка расходует
тот же 20 ₽ reserve, включая неуспех, без автоматической доплаты. Максимальный резерв
этого ресурса 200/600 ₽ на клиента/цикл **не изменился**. Его нельзя прибавить ещё раз
к существующей variable cost модели. Остальные API/infra не объявлены бесплатными.

Legacy оплаченные права сохраняются до previously paid end; новая политика описывает
общий дорогой ресурс, не отнимает сохранённые лимиты. У новых возможностей нет скрытой
платы; tracker при исчерпании quota останавливается и сообщает неполный результат.
Частое автоматическое публичное SEO несовместимо с такими квотами: рекомендуются
редкие ручные замеры/собственные WB queries, а не круглосуточное rank tracking.

1. Выполнено: безопасность денег/rights/source provenance, nulls/units/атрибуция,
   conflict/unknown guards, сохранность ядра и воспроизводимые примеры.
2. До выпуска: закрыть прежний P0 ключа, изолированный PG/Redis/Celery/restore,
   WB допуск/цена, банк sandbox/чек, внешний proxy cap. Это не меняется новым аудитом.
3. После gates: до 5 пилотов, измерить source completeness, API/bytes/browser seconds,
   human queue/support minutes и завершённые действия. При неподъёмном времени
   ограничить приём клиентов/частоту/пакет, затем пересчитать цену явно.
4. По evidence пилота: pending карточек/ручная очередь/новые event scopes; затем CPC,
   stock availability и расширенные сценарии только при наличии запроса/данных.
5. Не делать сейчас: AI для галочки, эластичность без истории, внешнюю market analytics,
   автоматические закупки и обещание причинного роста A/B.

Существующие 17 клиентов безубыточности и остаток владельца при 25/100 остаются
условными результатами старой модели без неизвестной WB fee. Новая проверка не
подтверждает эту fee, тариф прокси, счета и фактическую доступную мощность владельца.
