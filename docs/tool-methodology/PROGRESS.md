# Журнал предметного этапа GlaDO

Продолжение 16.12.2026: [production launch](../production-launch/PROGRESS.md),
[release gates](../production-launch/RELEASE_GATES.md),
[свежие проверки](../production-launch/PRODUCTION_TEST_REPORT.md).
Ниже — исторический журнал предметного этапа, его цифры не заменяют новые прогоны.

Срез: 15.12.2026, Europe/Moscow. В обоих репозиториях
`improvement/tools-methodology-20261215`, от чистых коммерческих кандидатов:
backend `159edbc1b5f35e48c48c8dadc58ef44855d24cf9`,
frontend `3ca36642deeef4802008b9761ad07fcdc5390ffa`.

Применимых AGENTS.md не найдено. Прочитаны задание, master prompt и коммерческие
отчёты. Рабочка и воронка — обязательные самостоятельные модули; удаление/замена
и унификация с потерей сценария исключены.

## Карта результатов

- [TOOLS_LOGIC_AUDIT](TOOLS_LOGIC_AUDIT.md): 14 паспортов, цепочки исходников,
  формулы/качество/границы и пять самостоятельных выводов на инструмент.
- [TOOLS_MARKET_MATRIX](TOOLS_MARKET_MATRIX.md): публичные WB/MarketGuru/MPSTATS/
  MPFINASSIST, NIST, дата/доступ/неизвестное и 2–3 ориентира там, где они доступны.
  MPSTATS A/B прочитан настоящим headless Chromium; закрытых кабинетов не было.
- [TOOLS_REFERENCE_CASES](TOOLS_REFERENCE_CASES.md): по пять классов для 14 сценариев,
  независимые oracle/actual, воспроизводимые tests/scripts/JSON до/после.
- [TOOLS_IMPROVEMENT_OPTIONS](TOOLS_IMPROVEMENT_OPTIONS.md): минимальное/усиление/
  отличия, рекомендация, часы диапазоном, API/прокси/хранение/support/тариф.
- [CORE_MODULES_PRESERVATION](CORE_MODULES_PRESERVATION.md): самостоятельные маршруты,
  настройки/история/разрезы, комментарии/cabinet, Decimal/source и миграционный план.
- [TOOLS_CHANGELOG](TOOLS_CHANGELOG.md): изменения поведения и результаты проверок.
  Коммерческие readiness/acceptance/test report связаны с новым этапом.

## Коммиты и проверяемые HEAD

Backend code:
- `8eee8467f32e8fceb7e153e72e379c850114b846` — формулы/guards/source/scope,
  миграции, воспроизводимые эталоны и тесты.
- `b2146606429c89c16c7e137693f7e3017be7c6dd` — cache generation: комментарий
  сразу виден после add/delete, eviction не возвращает старое, mixed-owner агрегат
  инвалидируется по всем владельцам рядов.

Frontend code: `07b4f7197b4c6395c4390ddee92724c7ed94e2d2` — объяснения ограничений,
pending/manual состояния, cabinet scope/cache/form/link, reload initialization,
SPA extension и protected E2E.
`bcd95969daf984403d9aa172b2a2af0a79996862` — сохранение cached result/manual dates
обоих core modules при повторных StrictMode effects. Frontend HEAD — этот commit.

Этот файл фиксирует проверенные code HEAD. Итоговый backend HEAD после коммита
самих отчётов записывается снаружи обоих репозиториев в
`C:\my_projects\Glado\COMMERCIAL_PROGRESS.md`, чтобы не создавать самоссылку SHA.
Текущий tip также воспроизводится командами `git rev-parse HEAD` в каждом repo.

## Итоговые проверки

- Independent harness:3/9 до →9/9 после. Money source100/12 →12.34/12.34.
- Native MV3 Chromium: SPA context baseline неверный, current верный; без live WB.
- Финальный full backend:426 tests,225.583s, OK;4 PG-only skipped.
- Финальный frontend:129 tests/35 файлов,64.77s; format/lint/type/test/build/size
  прошли. JS220.56kB Brotli (limit450), CSS33.53kB (limit120).
  Отдельная reload regression suite3 tests/2 files прошла.
- Финальный предметный runner:158 tests,25.613s, OK, machine-readable outcomes;
  отдельно core9 tests включает add/delete/eviction/mixed-owner.
- Storybook build, Django check, migrations dry-run, public catalog sync прошли.
- Gitleaks code diff backend/frontend/cache:0; full-history incident остаётся открытым.
- Финальный simulator:25 client checks и 12 browser cases desktop/mobile прошли,
  включая сохранность отдельных core forms/settings/comments после reload.
  Найденные им stale LocMem comment/StrictMode reset исправлены.
- Машинный итог: [verification-summary.json](evidence/verification-summary.json),
  client results: [simulator-integration.json](evidence/simulator-integration.json).
  Полные локальные логи вне Git: `.audit-tools/tools-*-verified.log`;
  simulator artifacts: `.wb-sim/run-20261215-175228-248975/`.

Рабочие БД/env/ключи, реальные WB writes/платежи не затронуты. Новые миграции
проверены только на изолированной SQLite/simulator DB; никакого production apply.

## Экономика и внешние условия

Владелец: ИП УСН «Доходы»; счетов нет. Его доход — остаток после расходов бизнеса,
без условной оплаты часа и предполагаемых личных вложений. Региональная ставка/
НДС неизвестны. Тарифы 1290/2490 ₽ на 30 дней сохранены. Search attempt делит прежнюю
public quota10/30 с price pages, включая повторы/ошибки; reserve20 ₽/attempt,
maximum200/600 ₽/цикл не вырос. Нет нового платного AI/провайдера.

Открыты прежние release gates: исторический encryption key в двух локальных env
(P0), PostgreSQL/Redis/Celery/restore, WB регистрация/цена/тип токена, банк sandbox/
partial refund contract/чек/НДС, внешний proxy billing cap и реальные счета,
полевые качество/спрос/performance/support. Они не мешают независимому этапу
по прямому заданию владельца и не считаются закрытыми.

Реальные causal uplift/organic attribution/stockout-adjusted forecast/бухгалтерское
равенство/полезность сигналов/1000 клиентов не доказаны. Они отмечены отдельно
в паспортах с конкретным способом следующей проверки. Ротация реального ключа,
публикация, расходы и реальные внешние изменения требуют отдельного разрешения.

## Статус этапа

Все доступные независимые работы нового задания завершены: аудит/рынок/эталоны,
варианты/стоимость, подтверждённые исправления, сохранность ядра, регрессии,
связь с коммерческой приёмкой и отдельные коммиты. Новые У/О варианты — оценённый
backlog, не незавершённые обещания текущей реализации. Публикация остаётся
заблокированной перечисленными внешними условиями; реальные расходы/ключи/WB
не изменялись. Следующий этап — согласованный стенд/ротация и ограниченный пилот
после release gates, без самовольных внешних действий.
