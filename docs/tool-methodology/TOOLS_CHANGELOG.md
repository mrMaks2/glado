# Изменения поведения и доказательства

Срез 15.12.2026. Согласованные ветки обоих репозиториев:
`improvement/tools-methodology-20261215`; исходные HEAD159edbc1 /3ca3664.
Code commits: backend `8eee8467f32e8fceb7e153e72e379c850114b846` и
`b2146606429c89c16c7e137693f7e3017be7c6dd`; frontend
`07b4f7197b4c6395c4390ddee92724c7ed94e2d2` и
`bcd95969daf984403d9aa172b2a2af0a79996862`. Финальный tip после отчётов —
в [PROGRESS](PROGRESS.md) и внешнем `COMMERCIAL_PROGRESS.md`.
Это отдельный этап от `improvement/commercial-ready-20261215`; старые исправления сохранены.

## Внедрено

| Область | Было → стало | Подтверждение |
| --- | --- | --- |
| Rights/refund | Равные timestamp могли отнять позже оплаченный advanced → serialized grant ledger order, независимое full renewal сохраняется |2 equal-time/reverse-quote-order regressions, payments lifecycle |
| Репрайсер | Разные размеры могли считаться одной ценой; NaN/Inf не отвергались явно; шаг назывался достижением target → manual sizes/finite check/goal flag | price methodology, source tests, exact payload oracle |
| Репрайсер/общая стратегия | Legacy allocated spend принимался за источник рекламных затрат → observed-source requirement при использовании ad unit cost/росте рекламы | RepricerSpendProvenanceTests, StockDemandGuardTests |
| Автобиддер | Official min пересиливал seller max; CPC/unknown могли трактоваться какCPM → incompatible block, explicitCPM, final payload bounds/units | BidMethodologyTests, campaign budget/placement tests |
| A/B | Normal approximation на 4 событиях давала ложную 5% significant → Fisher two-sided для sparse, bounded work/unavailable | independent integer combination oracle;0/10000 vs4/10000 p≈.125 |
| Дневные деньги | Campaign cash×доля views вместо SKU spend, Integer truncation →nms.sum/sum_price и Decimal, source/unknown | money-source before/after +6 source/precision tests |
| Рабочка/воронка | Mixed cabinets, missing→zero, wrong placement revenue, cache терял quality → explicit token/comments, weighted/null/source formulas, complete metadata | CoreModulesMethodologyTests,6 money tests, protected UI E2E |
| Комментарии и кэш | LocMem invalidate был no-op и UI видел старый комментарий → owner generations/cache v5, корректный add/delete и mixed-owner invalidation |2 новые cache regressions и protected desktop/mobile E2E |
| SEO | Invalid response означал not_found, HTTP search не делил public budget → schema error, depth metadata, per-attempt allowance |4 methodology cases, real result-count offset |
| Карточки | Partial update обнулял непереданные поля, gallery не проверяла индексы → merge+version+fresh GET, exact permutation |4 update safety tests и versioned simulator workflow |
| Карточки UI | API acceptance выдавалось за новую actual card →pending_confirmation и reload actual | API contract + browser workflow, no optimistic overwrite |
| Остатки | Zero orders→0 дней покрытия, needs выглядел прогнозом →unknown cover, explicit observed calendar/heuristic wording |4 methodology + planning/procurement suites |
| Финансы | Противоречивые storage aliases молча выбирались →Decimal conflict detection, blank alias сохранён корректно |3 methodology + financial/report revision suites |
| Общая стратегия | Calendar average принимался за спрос без stockout, zero stock без ETA мог не блокировать →manual demand, fresh positive stock guard |5 stock/demand/source tests + joint plan regression |
| Автоответы | Негатив/чувствительный отзыв мог получить шаблон, timeout мог повлечь повтор →manual triage, fresh fingerprint, sending/unknown ledger/unique pending |7 reply safety cases, existing daily/templates |
| Сигналы | Старый/estimated/future stock и preview-success давали ложное доверие →fresh actual, source/time/threshold, applied only |5 signal/context tests |
| Контекст | SameSKU detail/cache и funnel links теряли cabinet →selected scope/key/form/link; старый timeline явноworkspace | backend scoped API/action tests, query cache/form/productActions frontend |
| Восстановление страницы | Начальный пустой global context после reload сбрасывал восстановленный результат Рабочки → cabinet/SKU берутся из URL при создании начального состояния | protected desktop/mobile reload case, full frontend check |
| Расширение | SPA кнопка оставалась на первом SKU, grid угадывался кактовар →updates/removes explicitSKU, safeorigin |3 JSDOM + native MV3 baseline/current |
| Каталог тарифа | Public quota описывала только price pages →одна общая quota price/search attempts | backend catalog exporter/check, Home/ResourceUsage UI |

Новые миграции: feedback_tools0002 (fingerprint/status/unique pending) и
statistics_app0005 (source/Decimal). Они применялись **только** в изолированных
тестовых БД/симуляторе. Рабочие данные, ключи/env, реальные WB/платежи не менялись.
Миграции не удаляют историю/комментарии, старые оплаченные права не уменьшаются.

Дополнительно: повторный StrictMode effect сбрасывал cached result Рабочки и
менял cached manual dates воронки. Синхронизация теперь выполняется только при
действительном изменении фильтров;3 regression cases (2 в StrictMode) прошли.
Одной инициализации cabinet из URL для этого было недостаточно.

## Проверки

| Проверка | Результат / предел доказательства |
| --- | --- |
| Full backend, финальный код |426 tests,225.583s, OK;4 PostgreSQL-only skipped |
| Scoped workspaces после исправления links |45 tests,39.263s, OK; вошли и в следующий полный прогон |
| Provenance/demand/price guards |17 tests,.311s, OK; вошли в 426 |
| Named methodology runner | 158 tests,25.613s, OK; machine-readable [outcomes](evidence/methodology-test-results.json) |
| Independent harness |3/9 before→9/9 after; [JSON](evidence/reference-after.json), expected constants заданы до функций |
| Money source |100→12.34; поле 12→12.34; source+Decimal round trips |
| Frontend |129 tests/35 files,64.77s; format/lint/type/test/build/size прошли. JS220.56kB/CSS33.53kB Brotli при limits450/120 |
| Storybook | Build successful; не тест реальной WB полезности |
| Native extension | Chromium160.0.8195.19: реальный MV3, synthetic intercepted HTML, baseline/current |
| WB simulator |25 client checks +12 desktop/mobile cases прошли; включая отдельный сценарий сохранности ядра. Artifacts `.wb-sim/run-20261215-175228-248975/` |
| Django/catalog | check clean, makemigrations --check clean, sync_plan_catalog --check clean |
| Security diff | Code diff backend/frontend/cache/reload:0; итоговый docs diff:0. Исторический инцидент остаётся, dependencies не добавлены |

Предварительные красные результаты не скрываются: full regression417 нашёл latent
refund-order bug (исправлен); первые autobidder fixtures не задавалиpayment_type
(исправлены на explicitCPM, production guard не ослаблен); extension test использовал
Vite URL вместо filesystem path (fixture исправлен). Новый core E2E сначала искал
placeholder вместо уже выбранного SKU chip; исправлен locator, поведение UI сохранено.
После исправления locator тот же сценарий нашёл реальный stale comment из LocMem:
исправлен cache generation, добавлены add/delete/eviction/mixed-owner regressions.
Следующий шаг reload выявил сброс восстановленного результата при позднем чтении
URL cabinet: начальный контекст перенесён в инициализацию App. Прогон, затронутый
изменением App через dev HMR, остановлен и заменён новым на неизменяемом коде.
Один ранний simulator run не распозналempty HTML; последующий полный run прошёл,
причина единичного сбоя не установлена. Нельзя выводить SLA из одного повтора.

Машинный итог всех основных проверок: [verification-summary.json](evidence/verification-summary.json).
Счёт subset не прибавляется к общему backend: это повтор выбранных кейсов.

## Что не стало подтверждённым

Реальный WB confirmation/Basic capacity/стоимость API, visitor-randomized A/B,
точная organic/placement атрибуция, прогноз stockout demand, полное бухгалтерское
равенство, полезность сигналов/расширения и нагрузка 1000 клиентов не доказаны.
Новые платные функции ИИ и проверок открытых страниц не добавлялись. Общая квота не выросла.

Открытый исторический ключ остаётся P0; PG/Redis/Celery/restore, WB регистрация,
банк sandbox/НДС, proxy billing cap и счета остаются внешними gates.
[RELEASE_READINESS](../commercial/RELEASE_READINESS.md) по-прежнему блокирует публикацию.
