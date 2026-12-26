Мониторинг GlaDO: Prometheus, Grafana, Alertmanager
=================================================

Состав и границы
---------------
Prometheus опрашивает Django, отдельный Celery exporter, PostgreSQL, Redis,
Grafana, Alertmanager и самого себя каждые 30 секунд. Node exporter подключается
отдельным файлом только на Linux ВМ. Резервные копии stage подключаются отдельно.
Данные Prometheus хранятся 15 дней с лимитом 5 GB; Grafana и Alertmanager имеют
свои постоянные тома. Ротация Docker-логов включена. Образы закреплены версиями.
Exporter работает непривилегированным пользователем с минимальными зависимостями
и их хешами; доступ к Docker socket ему не требуется.

Четыре дашборда в папке GlaDO устанавливаются автоматически:
  API: доступность, RPS, ошибки, p95, маршруты, зависимости;
  Celery and WB: очереди, воркеры, события задач, runtime, beat heartbeat, WB 429;
  Data quality: кабинеты, свежесть, ошибки синхронизации, токенов и уведомлений;
  Infrastructure: PostgreSQL, Redis, backup/restore, Linux CPU/RAM/диск, мониторинг.
Источники данных и JSON дашбордов версионируются; изменения делаются в репозитории.
Для регенерации JSON: python scripts/generate_monitoring_dashboards.py.

Alertmanager получает правила из monitoring/prometheus/rules/glado.yml.
Сейчас receiver=disabled: внешних отправок нет. CI/CD и deploy pipeline не меняются.

Быстрый локальный запуск с настоящими Docker PostgreSQL / Redis / Celery
---------------------------------------------------------------------
Из корня backend:

Требуется Docker Compose >=2.24.4 для безопасной замены списка ports в overlay.

  python scripts/prepare_monitoring.py --mode local --app-project glado --database glado

Если Compose-проект приложения называется иначе, передайте его фактическое имя.
Имя БД должно соответствовать dev.env. Скрипт не меняет dev.env, не запускает
контейнеры и не подключает Telegram. Создаются monitoring/secrets и generated,
исключённые из Git и Docker build context. Повторный запуск сохраняет секреты
и runtime.env, но обновляет сгенерированный prometheus.yml и host discovery.
Параметры существующего runtime.env при смене режима проверьте самостоятельно.

После обычной настройки dev.env запустите приложение с overlay:

  docker compose -f docker-compose.yml -f monitoring/compose.local.yml up -d --build

Overlay подключает файл токена к web, включает общие WB-счётчики и запускает
Gunicorn через entrypoint для корректного сбора метрик всех процессов. Миграции
и collectstatic сохраняются. Redis получает AOF и noeviction: брокер задач и
распределённые блокировки нельзя вытеснять как обычный кэш. В перспективе
разделите брокер и кэш на разные Redis-инстансы; DB 0 и DB 1 память не изолируют.

Подготовьте отдельную роль PostgreSQL с pg_monitor, без прав записи в таблицы:

  docker compose cp monitoring/postgres/create-monitor-role.sql db:/tmp/create-monitor-role.sql
  docker compose exec db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f /tmp/create-monitor-role.sql'

На запрос \password введите значение из
monitoring/secrets/postgres-exporter-password. Не передавайте пароль в аргументах
командной строки. Если у PUBLIC отозван CONNECT, администратор отдельно выдаёт
glado_monitor право CONNECT только к нужной БД. Настройте TLS sslmode=verify-full
и сертификаты для удалённой БД; disable используется только в локальной сети Docker.

  docker compose --env-file monitoring/generated/runtime.env -f docker-compose.monitoring.yml up -d --build

Интерфейсы доступны только с локальной машины:
  Grafana:       http://127.0.0.1:3000  пользователь glado-admin
  Prometheus:    http://127.0.0.1:9090
  Alertmanager:  http://127.0.0.1:9093
Пароль Grafana: monitoring/secrets/grafana-admin-password. Он не выводится скриптом.
Не открывайте эти порты наружу. Для ВМ используйте SSH-туннель или отдельно
настроенный HTTPS reverse proxy с аутентификацией. При HTTPS включите
GF_SECURITY_COOKIE_SECURE=true и задайте GF_SERVER_ROOT_URL. При изменении портов
поправьте ссылки интерфейсов и --web.external-url Prometheus.

Секретные каталоги на Linux создаются с правами 0700, файлы 0644 для чтения
непривилегированными контейнерами через индивидуальные read-only bind mounts.
Не расширяйте права каталогов. На Windows ограничьте ACL папки владельцем.
Для ротации Grafana после первого запуска используйте admin UI/CLI: изменение
файла стартового пароля не меняет пароль уже существующей учётной записи в БД.

Подготовка будущей stage / production ВМ
-------------------------------------
Мониторинг разворачивается вручную; он не запускается автоматически при push.
Образы backend/browser должны содержать текущий код. Сначала соберите их и
укажите BACKEND_IMAGE / BACKEND_BROWSER_IMAGE в используемой .deploy.env.

  python scripts/prepare_monitoring.py --mode stage --app-project backend --database glado --host

Приложение использует исходный stage Compose плюс monitoring/compose.stage.yml:

  docker compose --env-file .deploy.env -f docker-compose.stage.yml -f monitoring/compose.stage.yml up -d

Настройте роль PostgreSQL описанным выше способом, используя те же аргументы
-f и --env-file для команд cp/exec. Затем мониторинг:

  docker compose --env-file monitoring/generated/runtime.env -f docker-compose.monitoring.yml -f monitoring/compose.host.yml -f monitoring/compose.backups.yml up -d --build

До запуска проверьте реальные имена backup-томов в generated/runtime.env:
MONITORING_BACKUP_VOLUME, MONITORING_RESTORE_VOLUME, MONITORING_OFFSITE_VOLUME.
Они вычисляются из --app-project. Подключаются существующие тома, только для чтения.
Не подключайте compose.backups.yml, если backup-сервисы ещё не настроены.
Node exporter требует Linux; на Docker Desktop мониторит Linux VM Docker,
а не Windows. Он не нужен для локальной разработки на Windows.
Внешняя сеть приложения по умолчанию glado-stage-network. Для своей топологии
отредактируйте MONITORING_APP_NETWORK, адреса БД/Redis и цели scrape.
Для Redis с ACL/TLS задайте корректные URI и отдельного пользователя мониторинга;
не используйте публичные порты. Текущие Compose GlaDO используют private Redis без ACL.

Остановка мониторинга не останавливает приложение:

  docker compose --env-file monitoring/generated/runtime.env -f docker-compose.monitoring.yml down

Тома сохраняются. Не применяйте down --volumes к рабочему мониторингу или приложению.
Следите за диском ВМ: лимит retention не резервирует место для PostgreSQL/backup.

Telegram: подготовлено, но не подключено
--------------------------------------
Бот поддержки/уведомлений приложения не используется Alertmanager.
Подготовлены отдельный receiver, HTML-шаблон, resolved-уведомления, группировка,
периоды повторов 4 часа / 1 час для critical и подавление warning при critical.
Watchdog исключён из Telegram. Шаблон ограничивает одну отправку пятью алертами;
HTML экранируется механизмом шаблонов Alertmanager.

Когда подключение будет разрешено:
  1. Создать отдельного operations-бота, добавить в закрытый чат дежурных.
  2. Сохранить его токен в monitoring/secrets/telegram-bot-token, без Git.
     Используйте LF без CRLF; на Linux файл 0644 внутри приватного каталога 0700.
  3. Скопировать alertmanager/alertmanager.telegram.yml.example в
     generated/alertmanager.telegram.yml и заменить chat_id числовым ID чата.
  4. Проверить файл amtool check-config; пример с placeholder не предназначен
     для реальной отправки. Не подставлять имя канала вместо числового chat_id.
  5. Добавить -f monitoring/compose.telegram.yml к запуску мониторинга,
     пересоздать только alertmanager и проверить один тестовый алерт / resolved.

До выполнения этих действий никаких запросов к Telegram нет. Один лишь файл
шаблона или токена не включает отправку. Default receiver остаётся disabled.
В Git не попадают ни токен бота, ни ID рабочего чата.

Метрики и ограничения
--------------------
/metrics/ требует Bearer METRICS_TOKEN или файл METRICS_TOKEN_FILE. Без корректного
токена возвращает 404; ответы не кэшируются. Внутренний HTTP разрешён только
этому маршруту, остальные HTTPS-настройки сохраняются. Overlay добавляет web
в разрешённые внутренние имена. Не проксируйте /metrics/ в публичный ingress.
HTTP middleware не включает health/readiness/scrape в пользовательские RED-метрики.
Метки содержат только шаблоны URL, методы и статусы; нет пользователей, кабинетов,
SKU, токенов, параметров запросов или текстов ошибок. Latency измеряет создание
ответа Django, не передачу streaming body. Статика Nginx и браузерные Web Vitals
в эти метрики не входят.

Gunicorn: entrypoint создаёт новый PROMETHEUS_MULTIPROC_DIR до импорта Python,
gunicorn.conf.py обслуживает child_exit. Каталог не делится между контейнерами,
web и Celery. При ручном запуске Gunicorn вне Docker создайте отдельный пустой
каталог и экспортируйте PROMETHEUS_MULTIPROC_DIR до запуска. Не используйте --preload
и не отключайте child_exit hook без повторной проверки сбора. После рестарта
контейнера счётчики закономерно обнуляются; rate/increase учитывают сбросы.

Статический scrape web рассчитан на один контейнер с несколькими Gunicorn workers.
Для нескольких реплик настройте индивидуальные scrape targets / service discovery;
сбор через балансировщик не агрегирует их счётчики.

Очереди: суммируются четыре Redis priority list (0/3/6/9), а не только LLEN(api).
Отдельный exporter проверяет active_queues через Celery RPC раз в 30 секунд.
Потеря событий помечается метрикой; события задач ограничены по памяти и могут
теряться при рестарте. Это диагностика, не финансовый аудит и не exactly-once учёт.
Задачи группируются по известным модулям, UUID/args/kwargs не экспортируются.
Beat heartbeat проходит настоящий путь scheduler -> broker -> API worker.
Если меняете Kombu priority_steps/sep/global_keyprefix, синхронизируйте exporter.

WB-счётчики агрегируются через Redis между web и воркерами; считаются попытки
общего observe_wb_api_response, включая 429 и повторы, без запросов из кэша.
Прямые media/DOM запросы вне этого транспорта в счётчик не входят. Сбор включается
MONITORING_WB_METRICS_ENABLED. При недоступном Redis срабатывает короткий timeout
и circuit breaker; сбой мониторинга не должен останавливать запросы к WB.

Отключённые offsite backup не вызывают ложный алерт. При включении удаляется
старый .disabled даже при ошибке первой копии — иначе healthcheck скрывал бы сбой.
glado_stale_automations оставлен для совместимости, но не используется как paging
сигнал: легитимное отсутствие изменений или выключенное расписание не равно сбою.
Пороги ошибок/latency/очередей — стартовые значения; настройте по базовой нагрузке
и времени выполнения задач. Для низкого трафика HTTP error/latency алерты имеют
минимальное число запросов. Сам мониторинг на одной ВМ не сообщит о потере всей
ВМ: для этого нужен внешний uptime/dead-man сервис и отдельная точка доставки.
Watchdog подготовлен для такого подключения, но внешний сервис не подключён.

Проверки
--------
  pip install -r monitoring/requirements-checks.txt
  python scripts/run_local_checks.py test monitoring.test_metrics glado_project --noinput
  python scripts/check_monitoring.py --promtool /path/to/promtool --amtool /path/to/amtool
  python scripts/smoke_monitoring.py

check_monitoring проверяет Prometheus/Alertmanager, Telegram-шаблон, PromQL всех
дашбордов и шесть сценариев правил, включая отсутствие ложного алерта при малом
трафике и отключённом backup. Используйте версии promtool/amtool из Compose.
smoke_monitoring требует Docker Compose >=2.24.4 и интернет для первого build/pull.
Он создаёт уникальный временный Compose-проект с отдельными БД, сетью, томами,
случайными localhost-портами и только тестовыми секретами. Проверяет настоящие
Gunicorn / PostgreSQL / Redis / Celery / beat / Prometheus / Grafana / Alertmanager,
включая события ошибок задач, получение алерта и перезапуск Gunicorn worker.
Telegram отключён. В finally удаляются только созданные им контейнеры и тома.
Логи и results.json сохраняются в monitoring/generated/smoke (Git игнорирует).
Не запускайте два smoke одновременно: каталог артефактов общий.

Действия по инцидентам: monitoring/RUNBOOK.txt.
Официальные источники:
  https://prometheus.github.io/client_python/multiprocess/
  https://prometheus.io/docs/practices/instrumentation/
  https://prometheus.io/docs/alerting/latest/configuration/
  https://grafana.com/docs/grafana/latest/administration/provisioning/
