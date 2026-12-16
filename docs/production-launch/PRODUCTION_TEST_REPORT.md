# Проверки кандидата

Дата: 16.12.2026. Только свежие результаты и фактические границы.
Полный набор:441 тест PostgreSQL,0 skipped (418,209 s); после последнего изменения
недельной истории WB —48 затронутых тестов PostgreSQL (13,536 s), включая новые
контрактные проверки. Отдельно11 HTTP tests симулятора. Frontend130 tests/37files,
format/lint/types/build/size;12 E2E desktop/mobile на чистой базе. Повторные и
пересекающиеся наборы не складываются.
Итоговые счётчики/версии/образы — [verification-summary.json](evidence/verification-summary.json)
и [manifest](evidence/release-manifest.json). Полные локальные логи:
`C:/my_projects/Glado/.audit-tools/release-*.log`; в evidence сохраняются короткие
результаты без секретов, трассировки браузера с токенами не публикуются.
Версии среды, команды и SHA256 журналов —
[execution-record.json](evidence/execution-record.json). Результат нового пустого
контура — [production-runtime.json](evidence/production-runtime.json): UID10001,
read-only, cap_drop ALL, закрытые DB/Redis, отдельная app role и0 WB-токенов/платежей.

| Проверка | Доказательство и граница |
|---|---|
| Backend | PostgreSQL, полный набор с обнаружением `common`; четыре прежних concurrency-case выполнены, не skipped. После email-only исправления набор повторён |
| Frontend | format/lint/typecheck/unit/build/size; HTML четырёх страниц, разделение публичного входа и полного приложения |
| DB/schema | Миграции чистой PG16.15 выполнены ролью без superuser/CREATEDB/CREATEROLE; drift отсутствует |
| Процессы | Gunicorn2, настоящий Redis, prefork Celery2; 12 задач в двух PID, очередь при выключенном worker, рестарт, SIGKILL дочернего процесса и повтор №2 — `worker-drill.json` |
| Beat | Kernel lock отклоняет второго; периодический heartbeat записан через broker/worker. Остановка beat не маскируется ручным вызовом heartbeat |
| Restore | `restore-summary.json`: 76 таблиц с row hashes, деньги/права/комментарии, расшифровка2 токенов, отдельная БД; затем ротация и новый процесс только с новым ключом, auth/bootstrap; AES-GCM roundtrip/tamper rejection |
| Browser | HTTP404/private noindex/no-JS легальные страницы/CTA/клавиатура/reduced-motion/consent/SMTP/verify/login; lab-профили и снимки в LANDING_ACCEPTANCE |
| WB simulator | Учебные HTTP-контракты и браузерные сценарии; не доказательство реального доступа GlaDO к WB |
| Деньги/банк | Предметные Decimal/идемпотентность/подписи/гонки/возвраты проверены тестами. **Банковский sandbox/терминал/receipt не проверены**, своего mock недостаточно |
| Изоляция | Существующие негативные API/роли/чужие кабинеты/файлы/квоты включены в полный backend-набор и E2E |
| Нагрузка | `resource-drill.json`: ограниченный read bootstrap,4 учебных товара, memory/net samples; не прогноз тысячи клиентов и не WB/proxy billing |
| Зависимости | pip-audit и npm audit; Gitleaks новых коммитов/production artifact. Исторический ключ не игнорируется: новый контур его исключает |
| ОС | Trivy0.77.0, runtime Debian13, обновлены доступные пакеты; исходный Debian12 имел critical3. Итоговый JSON/сводка показывают оставшиеся advisories; отсутствие fix не равнозначно отсутствию риска |

Публичные схемы WB сверены выборочно с актуальной официальной документацией:
[контракт/источники](evidence/wb-contract-check.json). Исправлена граница истории
без «Джем»: последняя неделя/20 товаров; старый период не запрашивается, данные
дольше этого срока возможны из локального накопления/разрешённой CSV-истории.
Это не полная автоматическая OpenAPI-валидация всех методов. Симулятор прежде
допускал недоступные даты, теперь возвращает400; настоящий HTTP guard проверен.

Финальные Python/npm и Gitleaks новых коммитов/содержимого production image:
известных уязвимостей зависимостей/утечек0; Nginx OS critical/high0 после
`apk upgrade`. Исторические133 Gitleaks findings (132 срабатывания на хешах и один
раскрытый ключ) не объявляются исправленными сканированием только нового диапазона.
Старый ключ исключён новым контуром и build context; действующая старая система
требует своей ротации. Первое повторение npm audit завершилось DNS ENOTFOUND;
успешный повтор сохранён отдельно, ошибка не считается чистым scan.

В частности, CVE-2025-7458 закрыта переходом на Debian13; ненужный gettext/libxml2
удалён из web image. CVE-2023-45853 в zlib Debian12 относится к не собираемому
contrib/minizip — [статус Debian](https://security-tracker.debian.org/tracker/CVE-2023-45853).
Остаточные пакеты/применимость перечисляются в security summary, без blanket-ignore.
Browser image имеет больше системных библиотек; публичные расходные функции
выключены и не открываются одним фактом успешной сборки.

Runtime scan: critical0, high49 (13 уникальных CVE), без доступных исправлений high.
Это не «чистый scan»: SQLite FTS/session/recover не используются — production
только PostgreSQL, чужие SQLite-файлы не принимаются; mount/nsenter/login/systemd-homed
не являются путями приложения, контейнер UID10001/cap_drop ALL/no-new-privileges/
read-only, systemd не запускается. dpkg/quilt, Perl tar и ncurses относятся к
локальным административным инструментам; приложение не передаёт им пользовательские
данные. Список статусов/пакетов сохраняется в `security-summary.json`. Требуется
повторная оценка при смене базы/команд/источника; найденные CVE не подавлены ignore-файлом.
Для browser отдельно сохраняется scan; libxml2 относится к upstream advisory
[CVE-2026-6653](https://security-tracker.debian.org/tracker/CVE-2026-6653),
Debian отмечает minor/no-dsa. Ограничения памяти/очереди и выключенный платный
источник не являются исправлением библиотеки; перед включением соответствующих
нагрузок нужен новый scan и проверка применимости/защиты на выбранном хосте.
Browser worker исключён из состава первого запуска профилем `paid-source`;
его critical1/high83 не скрыты и не считаются исправленными. Обычный production
compose не запускает этот компонент. Остаточные high web runtime перечислены
выше, с оценкой фактических путей исполнения и ограничений контейнера.

В ходе работ были неуспешные прогоны: неправильные test env URLs/SMTP, отсутствие
публикации порта internal network, обход discovery общего модуля, повторная
email-only регистрация и мобильный LCP. Они не считались успешными; затронутые
проверки выполнялись повторно. Исторические результаты не складываются с новыми.

Не проверено локально: реальный TLS/DNS/production host, удалённая доставляемость
почты, внешний bucket/ретенция/аварийный alert, WB contract/billing, sandbox банка,
полевой p75 и реальная клиентская поддержка. Это перечислено в release gates.
