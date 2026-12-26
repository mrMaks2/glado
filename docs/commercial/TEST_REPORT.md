# Проверки кандидата GlaDO

Ниже — исторические проверки коммерческого основания. Новые изменения отдельных
веток предметного этапа, их результаты/непройденные условия:
[TOOLS_CHANGELOG](../tool-methodology/TOOLS_CHANGELOG.md) и
[reproducible cases](../tool-methodology/TOOLS_REFERENCE_CASES.md).

Дата: 15.12.2026, Europe/Moscow. Проверенные исходники backend:
`447993e9a56db2fbea92ff5c3d4fe7429bd66f84`, frontend:
`3ca36642deeef4802008b9761ad07fcdc5390ffa`. Более поздний backend commit содержит
этот отчёт и артефакты. Окончательные HEAD обоих репозиториев записаны в общем
`C:\my_projects\Glado\COMMERCIAL_PROGRESS.md` после коммитов.

## Окружение и границы

Windows, Python 3.12.9 в отдельном `commercial-venv`, Django 5.2.20, SQLite
`:memory:`/отдельный simulator DB, locmem cache. Node 22.20.0, npm 10.9.4;
[версии frontend](evidence/frontend-versions.json). Chromium headless, desktop
1280 px и mobile 360 px для коммерческого сценария. Реальные WB mutations,
банк, продуктивная PostgreSQL и пользовательские данные не использовались.
Локальные env сравнивались в памяти только для проверки повторного использования
исторического ключа; его значение не выводилось. Docker CLI установлен, daemon
недоступен. Его запуск мог бы запустить ранее сохранённые контейнеры, поэтому
Docker Desktop автоматически не включался.

## Результаты

| Команда / проверка | Результат | Доказательство |
| --- | --- | --- |
| Исходный `run_local_checks.py test --noinput` | 322 теста успешно до изменений | [baseline backend](evidence/baseline-backend.log) |
| Исходный frontend test | 117 тестов, 30 файлов | [baseline frontend](evidence/baseline-frontend.log) |
| `python scripts/run_local_checks.py test --noinput` после основного изменения | 356 тестов, 266,099 с; OK, 4 skipped PostgreSQL-only | [backend final](evidence/backend-final.log) |
| Дополнительный `test api_tokens.test_encryption_rotation --noinput` после усиления ротации | 7 тестов успешно; этот отдельный прогон не выдаётся за повтор полного набора | [rotation](evidence/encryption-rotation.log) |
| `check`, `makemigrations --check --dry-run` | Ошибок и незаписанных миграций нет | [config/migrations](evidence/config-and-migrations.log) |
| `python scripts/sync_plan_catalog.py --check` | Каталоги семантически совпадают | тот же лог |
| `npm run check` | format, ESLint, TypeScript, 118 tests / 31 files, Vite build/prerender, size-limit успешно | [frontend final](evidence/frontend-final.log) |
| Размер production chunks | JS 218,91 kB / лимит 450; CSS 33,53 kB / 120, Brotli | тот же лог |
| `npm run build-storybook` | Сборка Storybook 11 успешна | [storybook](evidence/storybook.log) |
| `python scripts/run_wb_sim.py --test` | 25 client checks + 10 browser cases, 0 skipped/flaky; 118,027 с browser portion | [simulator](evidence/wb-simulator-final.log) |
| `python scripts/run_commercial_stack_checks.py --check-config` | Compose config корректен; сервисы не запускались | [config](evidence/config-and-migrations.log) |
| npm audit, pip-audit runtime/test lock | 0 известных уязвимостей в проверенных зависимостях | [security counts](evidence/security-summary.json), [runtime](evidence/python-runtime-audit.log), [test dependencies](evidence/python-test-audit.log) |
| Gitleaks полная Git history | Frontend 0; backend 133, из них 132 SHA-256 reference hashes и 1 подтверждённый ключ | [P0 и план](KEY_ROTATION.md); history scan остаётся блокирующим |
| Gitleaks diff от исходных HEAD до подготовленного кандидата | 0 новых находок в обоих репозиториях, включая комплект доказательств | [security counts](evidence/security-summary.json); старый ключ этим не отозван |

PowerShell перенаправлял stderr Django как `NativeCommandError`; в сохранённых
логах это сопровождает обычный test-runner output. Итоговый exit code проверялся
отдельно и равен 0. Строки 400/403/503 в негативных тестах — ожидаемые ответы.
Неудачный промежуточный прогон обнаружил отсутствующие optional media test deps
и live rate limiter в mocked card test. Они исправлены: test lock выделен отдельно,
в узком transport test замокан только limiter; production intervals не ослаблены.

## Что проверяет браузер

Реальный локальный login владельца, каталог/поиск/аналитика/экономика, составной
план с pending и фактическим подтверждением WB-симулятора, финансовый импорт и
закупка, редактирование карточки/медиа, запрет записи в чужой кабинет. Дополнительно:
конечные квоты тарифа, paused checkout, отсутствие горизонтального переполнения
документа при 360 px и 403 для ограниченного участника на billing API.
Регистрация/email и bank callbacks покрываются backend fixtures; полный путь с
реальной доставкой письма и банковским sandbox пока не подтверждён.

## Интерфейс и производительность

Снимки публичного блока тарифов:
[до desktop](evidence/screenshots/tariffs-before-1280.png),
[после desktop](evidence/screenshots/tariffs-after-1280.png),
[до 360 px](evidence/screenshots/tariffs-before-360.png),
[после 360 px](evidence/screenshots/tariffs-after-360.png).
«До» восстановлено из отдельного worktree точного commit `c52af183...`, собрано
текущим исправленным tooling. Обе страницы используют успешный anonymous bootstrap
fixture; фиксированная навигация скрыта только при снимке обрезанного блока,
чтобы не перекрывать тарифы. Это не сравнение закрытых кабинетов.
[Параметры снимков](evidence/screenshots/capture.json).

Рабочий тариф в симуляторе: [desktop](evidence/screenshots/payments-desktop.png),
[mobile](evidence/screenshots/payments-mobile.png). Видны конечные лимиты, остаток,
обновление периода, недоступность публичного источника и checkout.

До исправления loading state локальный CLS страницы тарифа был 0,393 / 0,775.
В двух повторных прогонах после исправления CLS = 0 на desktop/mobile.
В окончательном прогоне LCP 1,324 с / **2,640 с**, CLS 0 / 0;
[исходные значения](evidence/local-vitals.json). В предыдущем локальном повторе
mobile LCP был 1,908 с: результат чувствителен к dev compilation и общей нагрузке
машины. Мобильная цель ≤2,5 с в последнем прогоне не выполнена.
INP не измерен. Соединение loopback, без CPU/network throttling, dev Vite,
два синтетических SKU. Эти данные не являются полевыми Web Vitals и не подтверждают
производительность 500/1500 SKU или 1000 клиентов. До масштабирования нужны
production-build профиль, описанное устройство/сеть и p75/p95 повторных измерений.

## Воспроизведение

В чистом Python venv установить `requirements-test.txt` с hashes; Node 22,
`npm ci`, Playwright Chromium. Из backend:

```shell
python scripts/run_local_checks.py check
python scripts/run_local_checks.py makemigrations --check --dry-run
python scripts/run_local_checks.py test --noinput
python scripts/sync_plan_catalog.py --check
python scripts/run_wb_sim.py --test
python scripts/run_commercial_stack_checks.py --check-config
```

Из frontend: `npm run check`, `npm run build-storybook`, `npm audit --json`.
Аудит lock: `pip-audit -r requirements.txt --no-deps --disable-pip` и аналогично
`requirements-test.txt`. Для полного history scan: `gitleaks git --redact=100`;
его ненулевой результат сейчас ожидаем из-за открытого инцидента, а не игнорируется.

При отдельном изолированном Docker engine запустить полный
`run_commercial_stack_checks.py` для PostgreSQL row locks, Redis, отдельного
Celery worker и backup/restore. На текущей машине это **не проверено**. Реальная
ротация, банк sandbox, регистрация WB, полевые данные и счета перечислены в
[решении о выпуске](RELEASE_READINESS.md).
