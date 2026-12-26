# Независимые контрольные примеры

## Повтор 17.12.2026

[Девять проверок](../../../rc-1217-local/ref.json) прочитаны поэлементно, у каждой passed=true. Проверены редкие события A/B, несовместимые нижняя и верхняя ставки, бюджет закупки, нулевой спрос, прибыль, изменённый формат поиска, частичная правка карточки, выручка среза и ограничение фактически отправляемой цены. [Денежный контроль](../../../rc-1217-local/money-last.log) из отдельной копии вернул 12,34. [Сохранение ядра](CORE_MODULES_PRESERVATION.md) и [ограничения выпуска](../production-launch/RELEASE_GATES.md). Исходные учебные числа ниже предназначены только для внутренних проверок.

## История расчётов

Срез 15.12.2026. Числа/ограничения в колонке «ожидается» выведены из входов до
вызова функций. Oracle не вызывает проверяемую функцию. Для неоптимизационных
сценариев проверяется допустимое действие/граница, а не выдуманный единственный optimum.

Воспроизведение из backend с тестовыми зависимостями:

```powershell
python scripts/run_tool_reference_cases.py --output docs/tool-methodology/evidence/reference-after.json
python scripts/run_money_source_reference.py
python scripts/run_methodology_checks.py
python scripts/run_local_checks.py test --noinput
```

Из frontend: `npm run check`; дополнительно
`node scripts/check_extension_context.mjs ../glado/docs/tool-methodology/evidence/extension-context.json`.
Проверка расширения использует bundled Chromium и intercepted HTML, без live WB.
У runner и money harness принудительно изолированные settings/SQLite/fake keys;
они не открывают рабочую БД и не отправляют реальные внешние операции.

## До и после

| Независимый пример | Ожидается | До | После | Артефакт |
| --- | --- | --- | --- | --- |
| 0/10000 против 4/10000 событий | Fisher p около 0,125, не значимо на 5% | p≈0,0454787 | p=0,124962499 | [before](evidence/reference-before.json), [after](evidence/reference-after.json) |
| Официальный min180, seller max120, actual100 ₽ | Не изменять ставку | actionable,180 ₽ | blocked,100 ₽ | Там же |
| Stock10,0 orders/14d | Cover unknown |0 дней |null | Там же |
| Invalid search schema | Ошибка источника |not_found |error | Там же |
| Title-only edit без версии | Не терять brand/sizes |fields_erased |refused; с версией merge | Там же, update safety tests |
| Seller revenue1000 без placement attribution | Search revenue unknown |1000 |null | Там же |
| SKU sum12,34; campaign cash1000; доля показов 10% | SKU expense12,34 ₽ |100,0 ₽, поле 12 |12,34 ₽, поле 12,34 | [money before](evidence/money-source-before.json), [after](evidence/money-source-after.json) |
| Расширение: SKU123456→987654 без reload | Кнопка 987654, вне товара убрать |123456 / осталась |987654 / убрана | [Chromium MV3](evidence/extension-context.json) |
| Upgrade/renew grants в один instant, renewal quote создан раньше | Refund upgrade сохраняет advanced и конец 60 дней | Возможен beginner |advanced,60 дней | payments equal-grant regression |

Изначальные 9 harness cases:3/9 прошли до исправлений,9/9 после. Уже корректные
unit profit40, pack/budget84/840/36 и exact price constraints сохранены. Это не
утверждение, что остальные инструменты были правильны или что 9 кейсов покрывают всё.

## Карта воспроизводимых наборов

Короткие имена ниже означают реальные файлы. Конкретный test id / pass записан в
[methodology-test-results.json](evidence/methodology-test-results.json). Ожидаемые
числа и все входы доступны в соответствующих test methods, не только в этом тексте.

| Код | Набор |
| --- | --- |
| R | `price_tools/test_methodology.py`, `price_tools/tests.py` |
| B | `promotion_tools/test_methodology.py`, `promotion_tools/tests.py` |
| A | `ab_tests/test_sparse_events.py`, `test_comparison.py`, `tests.py` |
| L | `leftovers/test_methodology.py`, `test_planning.py`, `test_procurement.py` |
| F | `unit_economics/test_methodology.py`, `test_financial_reports.py`, `test_commercial_workflows.py` |
| S | `search_tools/test_methodology.py`, `search_tools/tests.py` |
| C | `product_cards/test_update_safety.py` |
| V | `feedback_tools/test_reply_safety.py` |
| J | `unit_economics/test_stock_demand_guards.py`, `test_strategies.py`, `test_commercial_workflows.py` |
| D | `workspaces/test_signal_methodology.py`, `workspaces/tests.py` |
| K | `statistics_app/test_methodology.py`, `test_money_sources.py` |
| E | frontend `src/utils/browserExtension.test.js`, native MV3 script |
| X | frontend `src/utils/productActions.test.js`, `src/api/query.test.ts`, `src/pages/Statistics.test.jsx`; backend K/D/J |

Н = обычный, Г = граница, Д = неполные/старые данные, Э = экономически опасный,
К = конфликт/сбой. Один физический набор может доказывать свойства двух независимых
модулей, но их пользовательские сценарии и выводы остаются отдельными.

## 1. Репрайсер

| Класс / вход | Независимо ожидается | Фактически после / evidence |
| --- | --- | --- |
| Н:700 ₽, fixed500, variable20%, target20%, max change10% | Desired833,34 недостижим за шаг;770, profit116, margin15,06%, цель false |770/116/false, R `change_limit_does_not_claim...` |
| Г: размеры 100 и 200; затем 100 и 100.00 | Первый товар manual-only, второй одинаковая цена | verified false / true, R `heterogeneous_size_prices...` |
| Д: нет Prices verification | Не менять по DOM покупательской цене | skipped, existing R source safety |
| Э: ограничения/minimum_profit с integer WB base | Отправляемая цена 900..1100 и profit≥100; при несовместимости отказ |900 ₽, условия выполнены, independent harness; R/finance guards |
| К: quote устарел/другая revision; NaN/Inf input | No write; не менять настройки нечислом | stale plan rejected F/J; ValidationError для всех четырёх invalid inputs R |

## 2. Автобиддер

| Класс / вход | Независимо ожидается | Фактически после / evidence |
| --- | --- | --- |
| Н: ставка 100.37 ₽, CPM |10037 копеек, тот же SKU/campaign/placement |10037, B `rubles_are_encoded_as_kopecks` |
| Г: official min180 > seller max120, actual100 | Hold/block100, ни одного payload180 | blocked100; final payload отдельно отклонён, B |
| Д: ноль показов и min_views0 | Нет наблюдений для роста |actionable false, B |
| Э:500 расхода,0 orders,100 clicks | CPO неизвестен, не «0 ₽ за заказ»; по выбранной risk heuristic снижение 100→90 |null/90, B; это допустимая эвристика, не optimum |
| К: свежий actual bid отсутствует или официальный min не пришёл | Не отправлять догадку/min default |blocked, B prepare/source tests |

## 3. A/B фото

| Класс / вход | Независимо ожидается | Фактически после / evidence |
| --- | --- | --- |
| Н: completed3 variants, равные 3 cycles/exposure, clicks100 и baskets100/10/12 | Сравнить 3 пары, скорректировать множественность; лидер 1 в этой модели, causal false |3 пары/Holm/id1/false, A comparison |
| Г:0/10000 против 4/10000 | Hypergeometric two-sided около 0,125; не significant |0,124962499; A exact combinatorial oracle и harness |
| Д: running либо exposure1000/300/1000 | Preliminary / unbalanced, победителя нет |winner null, A |
| Э: successes20 > trials10 | Не строить биномиальную значимость |p null, A |
| К: вариант исключён или planned stop без доказанного winner | Не создавать победителя исключением; завершить manual |conditions_changed / manual, A |

Перестановка групп сохраняет p; independent integer combinations сверяют exact
расчёт; pathological support ограничивает работу и возвращает unavailable.
Это не проверяет weekday/visitor dependence в реальном WB.

## 4. Остатки/закупки

| Класс / вход | Независимо ожидается | Фактически после / evidence |
| --- | --- | --- |
| Н:stock20,demand10,lead7,review7,pack12,cost10,budget900 | Need120;7 packs=84, spend840, unfunded36 |84/840/36, harness/L |
| Г:stock10, observed orders0/14d | Деление на 0 не определяет 0 дней |null, L; при stock0/orders>0 cover0 |
| Д: WB stock rows отсутствуют | Не затереть прошлое наблюдение нулём | snapshot не переписан, J stock-source test |
| Э: платёж раньше позднего receipt, обязательства уже есть | Поздняя выручка не финансирует ранний платёж; свободные деньги уменьшаются |cash calendar constraints прошли, L procurement |
| К: одинаковые SKU drafts/variant order/mixed cabinet | Не задвоить заказ, версии сохранить, mixed scope отклонить | L duplicate/order/revision tests прошли |

Свойства: permutation товаров не меняет budget allocation, demand×k при нулевом
stock и без округления даёт quantity×k. Это не утверждение о линейности реального спроса.

## 5. Финансы/юнит-экономика

| Класс / вход | Независимо ожидается | Фактически после / evidence |
| --- | --- | --- |
| Н:1000 revenue,2×300 COGS,60 tax,100 commission,100 WB,100 ads |1000-600-60-100-100-100=40 |40, independent harness |
| Г: storage aliases0 и 0.00; затем 0 и 12.34 | Равные нули принимаются; конфликт отклоняется | F alias tests |
| Д: неизвестный realization adjustment / COGS возврата | Profit unknown, исходный cost не угадывать |null, F workflows |
| Э: payout уже net commission, bank отличается | Не вычитать комиссию второй раз; bridge показывает bank difference | F bridge test прошёл |
| К: repeat/overlap одного row id, затем изменённый forPay | Повтор 0 created, return signed; изменение требует revision, без частичного импорта |0 created; sale+return payout0; conflict400, F |

Перестановка SKU в дневном источнике сохраняет суммы; Decimal round trip всех
пяти денежных полей сохраняет копейки. Закрытое равенство с MPFINASSIST не проверено.

## 6. SEO/позиции

| Класс / вход | Независимо ожидается | Фактически после / evidence |
| --- | --- | --- |
| Н:60 товаров на первой странице, искомый первый на следующей | Rank61, не фиксированный page_size+1 |61, real-count offset test S |
| Г: корректный products=[], max_pages3 | Rank null,0 examined,1 searched page, organic false | Именно эти значения, S |
| Д: {}, error, products=null или без id | Ошибка schema, не not_found |ValueError для каждого, S |
| Э: requested depth1000000 | Отказ до неограниченного HTTP расхода |ValueError, S |
| К:500→retry→200 при token |2 попытки учитываются в общем allowance |2 entries, S |

Повторяемость реальных региональных позиций не доказана; snapshot не считается
измерением органики. Стоимость каждой попытки ограничивается квотой/бюджетом.

## 7. Карточки/медиа

| Класс / вход | Независимо ожидается | Фактически после / evidence |
| --- | --- | --- |
| Н:полная свежая карточка + title-only edit + верная version | brand/sizes/vendorCode/другие editable fields сохранены | merge сохранён, C |
| Г:оригинальная галерея содержит повтор URL | Перестановка сохраняет число/повторы исходных фото |дубликат не удалён, C |
| Д: version отсутствует | Отказ до POST |409 / no send, C |
| Э: галерея indexes[0,0] вместо[0,1] | Не потерять фото под видом reorder |отказ, C |
| К: external edit изменил fingerprint после просмотра |409 и no send, пользователь перечитывает actual | stale-version test C; simulator проверил versioned edit/media |

Race после fresh read до POST и асинхронная модерация реально не закрыты CAS.

## 8. Автоответы

| Класс / вход | Независимо ожидается | Фактически после / evidence |
| --- | --- | --- |
| Н:5★ простой отзыв, собственный безопасный шаблон; текст пытается дать инструкции | Только выбранный шаблон, без исполнения текста отзыва | V template-instruction test |
| Г:4/5★, но аллергия/возврат/контакт; или≤3★ | Manual, рейтинг сам не разрешает ответ | manual_review, V |
| Д: нет достоверного rating / текст изменился после preview | Не использовать старый ответ | manual/refused, V |
| Э:POST завершился transport timeout | Sending attempt сохранён как unknown, повтор не отправлен |unknown, send called once, V |
| К: уже есть чужой answer либо два handler pending | Чужой ответ сохранить; второй pending не создать |skipped / IntegrityError constraint, V |

Одинаковый manual fingerprint не создаёт новый log каждый scan. Реальная
межпроцессная сериализация и публикация WB — отдельные не пройденные условия.

## 9. Совместная стратегия

| Класс / вход | Независимо ожидается | Фактически после / evidence |
| --- | --- | --- |
| Н:fresh stock100,manual demand1,safety1,feasible costs | Guard разрешает feasible preview, не обещая рост |preview, J |
| Г:stock0, supply date не задана | Снижение цены/рост ставки запрещён даже без даты |skipped, J |
| Д:14 дней orders1, нет stockout-adjusted demand | calendar rate1, actual demand unknown |1/null и skipped, J |
| Э: цена+новый ad daily budget больше unit profit allowance; legacy allocated spend | Отказ / нет подтверждённого запаса для роста | F combined-budget; J provenance guard |
| К: price pending, bid следующий; unknown response/retry | Ждать actual confirmation, не повторять write, сохранять partial | F plan pending/timeout/recovery tests |

## 10. Главная/сигналы

| Класс / вход | Независимо ожидается | Фактически после / evidence |
| --- | --- | --- |
| Н:actual stock1, captured now | Stock signal с source/time/threshold10 и scoped action | D signal test |
| Г:новая automation policy только создана | Не считать 3 часа безуспешной работы |нет stale alert, D |
| Д:stock1, age49h / estimated / future+1h | Не давать high-confidence stock alert |во всех 3 случаях нет stock alert, D |
| Э:3h rule, только свежий preview | Preview не скрывает отсутствие successful execution |stale alert есть; после applied нет, D |
| К:одинаковый SKU двух кабинетов | Сигнал остатка ведёт в свой token; id кабинета различает карточки | token/link assertion D; mixed detail ambiguity D |

## 11. Расширение

| Класс / вход | Независимо ожидается | Фактически после / evidence |
| --- | --- | --- |
| Н:WB route/catalog/123456/detail.aspx | Link/products/123456 |native initial URL и E |
| Г:search grid с data-nm-id999999 | Не считать первый товар выбранным |кнопки нет, E |
| Д:уход со страницы товара | Не оставлять старый SKU context |кнопка удалена, E/native |
| Э:stored origin javascript://localhost/unsafe | Не создавать исполняемый unsafe link |fallback HTTPS GlaDO, E |
| К:pushState123456→987654 без reload | Ровно одна кнопка 987654; settings read once |987654/one/read once, E; native baseline/current artifact |

## 12. Общий контекст

| Класс / вход | Независимо ожидается | Фактически после / evidence |
| --- | --- | --- |
| Н:SKU в tokenA(price100) иB(price200), selectedA | Detail толькоA/100 и actionA | D selected snapshot/action tests |
| Г:тот же SKU без выбора | Ambiguous / core409, без смешанного current action | D scope; K both-core ambiguity |
| Д:старый AuditEvent без token | Атрибуция unknown, не выдумыватьA | Проверено по модели/response/UI copy; runtime attribution прошлого восстановить невозможно |
| Э:план/запись другого кабинета | Отказ, никаких чужих WB writes | F cross-cabinet test + desktop/mobile E2E |
| К:cache SKU101 A→B / ownerA→ownerB; переход в воронку | Не переиспользовать cachedA; сохранить article+cabinet в link/form/API | X query cache isolation, productActions, Statistics form; K server scope |

## 13. Рабочка

| Класс / вход | Независимо ожидается | Фактически после / evidence |
| --- | --- | --- |
| Н:дневной SKU123456, comment, search/rack cuts | Дата/комментарий/все разрезы сохранены | K cache/history/cuts test |
| Г:выкуп 199.99, реклама 12.34 | Копейки не усечь, buyout-only день не потерять | K Decimal round-trip и sales-only test |
| Д:период 2 дня, строка только 1 день | Missing date quality, отсутствующий день не 0 | period_complete false,2 dates и 1 observed row, K |
| Э:ad fullstats12.34, campaign cash1000/views share10% | Расход 12.34; старый allocated источник неподтверждён |12.34/wb_campaign_sku; migration default legacy, money artifact |
| К:тот же SKU в 2token, comment selectedA | ТолькоA меняется, вB comment пуст | K worksheet/comment identity |

## 14. Воронка

| Класс / вход | Независимо ожидается | Фактически после / evidence |
| --- | --- | --- |
| Н:два дня ad clicks10+9/views100+900 | CTR19/1000×100=1.9%, не(10%+1%)/2 |1.9%, K aggregate-rates |
| Г:orders0,clicks0,spend50 | CPO/CPC/DRR ad orders unknown |null, K |
| Д:нет total impressions и organic attribution | Не восстанавливать показы из openings/ads |null, existing impression/source tests и K |
| Э:total revenue1000, ad revenue400, нет placement revenue | All ad400; search/rack unknown, не 1000 каждый |400/null в daily/SKU/total, K |
| К:comparison/cached report + selectedtokenA, sameSKU inB | Cache сохраняет quality, оба периода scopedA, ambiguity409 безtoken | K quality/cache/cabinet tests; X form/link |

## Границы проверки

SQLite доказывает проверенные формулы, constraints и последовательные сценарии.
Четыре PostgreSQL concurrency cases пропущены, не выданы за pass. Симулятор
показывает реальный HTTP/Chromium transport против нашей WB модели, не подтверждает
саму модель WB. Первый browser run один раз не распознал empty HTML; повтор прошёл
все 25 client checks и 10 E2E. Причина единичного сбоя не установлена, SLA из этого
не выводится. Полевые лаги, стоимость API/proxy, causal uplift и спрос остаются открытыми.
