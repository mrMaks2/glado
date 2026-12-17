# Выкладка нового пустого контура

Это подготовленная инструкция, не выполненная production-выкладка. Сначала
[gates](RELEASE_GATES.md) и [действия владельца](OWNER_ACTIONS.md). Не подключать
старые volumes/env/ключи и не использовать development compose.

## Проверенная пара от 17.12.2026

[Два исходных коммита, теги и полные image ID](evidence/release-1217.json). Обе ветки launch/market-20261217. Метки org.opencontainers.image.revision сверены с Git. Локальный тег может быть переназначен, поэтому проверять также ID. Артефакты приложения собраны до правки автономного сценария восстановления и документов. Пересобрать именно из указанных ревизий или сверить новый комплект повторно. Старые манифесты не использовать.

Проверенный стенд glado-release-market-prod1217 использует только новые данные, внутреннюю сеть и порт 43919 на loopback. У него нет внешнего TLS. На голом HTTP API перенаправляет к HTTPS, статический пример работает автономно. Реальный reverse proxy обязан перезаписывать входящий X-Forwarded-Proto. Симулятор glado-release-market-1217 с отдельной БД и адресом 43918 в выпуск не переносить. После перезапуска Docker можно вернуть уже созданные локальные контейнеры с указанными проектными именами. Не поднимать второй beat поверх действующего.

1. До первого внешнего доступа выполнить [условия этапа](RELEASE_GATES.md). Гостевой сайт может работать отдельно с закрытой регистрацией, отключёнными интеграциями и запретом доступа к внутреннему контуру. Команды полного запуска ниже относятся к коммерческому этапу. Аудит --commercial у текущей конфигурации намеренно завершается ошибкой.
2. Зафиксировать версии, предыдущую пару образов и состояние миграций по приложениям. Проверить новую пустую БД либо восстановление копии в изолированную БД. Изменений схемы в данном проходе нет. Нельзя автоматически откатывать чужие миграции.
3. При выпуске проверить scope для каждого владельца, роли, закрытие /admin/ и /metrics, прямой /register, старые MP4 и контрольную поставку заданий во все подписанные очереди. До включения запись и платежи должны отклоняться. Не повторять команды с неизвестным результатом. Перед возобновлением сверить внешние эффекты по идентификаторам.
4. После отката заново убедиться в совместимости схемы, журнале денег и выдаче прав, доступности отчётов и расшифровке токенов. Поднять один планировщик последним. Измерить время потери данных и восстановления. Открывать трафик только после контрольной проверки. Для первого старта без предыдущего релиза оставить закрытую страницу.

## Артефакты и приватная конфигурация

```sh
docker build --pull --build-arg VCS_REF="$(git rev-parse HEAD)" -f Dockerfile.production --target runtime -t glado-backend:RELEASE .
# В checkout frontend соответствующего проверенного коммита:
docker build --build-arg VCS_REF="$(git rev-parse HEAD)" -t glado-frontend:RELEASE .
```

Закрепить полученные image ID/digest и оба source SHA, сохранить предыдущий manifest.
Собирать из lock-файлов; обновление базовых образов требует повторного scan/smoke.
Production-образ работает UID10001; не содержит симулятора или тестовых файлов.

Проверенные локальные образы уже помечены source SHA: поле `immutable_local_tag`
в manifest, с полным image ID. Исходники брать из чистого checkout именно этих
source SHA; заключительный документационный коммит не меняет приложение.
Для согласованного переноса образов можно использовать `docker save -o RELEASE.tar
BACKEND_SHA_TAG FRONTEND_SHA_TAG`, сверить SHA256 файла и `docker load -i RELEASE.tar`
на хосте. Сверить image IDs с manifest до запуска; такой перенос пока не выполнялся.
Browser image в первый пакет запуска не включать. CI/registry push не выполнялись.

На согласованном Linux-хосте подготовить приватный каталог 0700 с владельцем
UID10001. `scripts/prepare_fresh_environment.py --directory PRIVATE_DIR` создаёт
**новые** файлы и отказывается перезаписывать существующие. Можно вызвать через
production-образ с bind mount приватного каталога. Не печатать их содержимое.
Отдельно настроить реальные SMTP/WB/банк/receipt/metrics/offsite и evidence-флаги
из `audit_production_config --commercial`: флаг без доказательства gate не закрывает.

```sh
export BACKEND_IMAGE=glado-backend:RELEASE
export BROWSER_IMAGE=glado-browser:RELEASE
export FRONTEND_IMAGE=glado-frontend:RELEASE
export BACKEND_ENV_PATH=/srv/glado/private/app.env
export POSTGRES_ENV_PATH=/srv/glado/private/database.env
docker compose -f docker-compose.production.yml config --quiet
docker compose -f docker-compose.production.yml up -d --wait db redis
docker compose -f docker-compose.production.yml --profile maintenance run --rm migrate
docker compose -f docker-compose.production.yml run --rm --no-deps web python manage.py check --deploy
docker compose -f docker-compose.production.yml run --rm --no-deps web python manage.py audit_production_config
# Только для коммерческого запуска после подтверждений. Остановиться при любом ненулевом коде.
docker compose -f docker-compose.production.yml run --rm --no-deps web python manage.py audit_production_config --commercial
docker compose -f docker-compose.production.yml up -d --wait web worker beat backup frontend
```

Миграции выполняются один раз отдельной задачей; web не мигрирует при каждом
рестарте. PostgreSQL bootstrap-role создаёт отдельную `glado_app` без superuser,
CREATEDB/CREATEROLE. DB/Redis не публикуются. Один beat держит flock на общем volume;
второй экземпляр завершается. Не задавать разные beat-volumes для реплик.

Профиль paid-source не запускать. BROWSER_IMAGE нужен для разбора compose даже без профиля. Указанное имя не разрешает сборку и запуск browser. В первом пакете нет этого образа, разрешений на публичные источники и расходного бюджета. У допущенных задач очереди api,stats,automation,long. Профиль требует отдельного решения по источникам, ограничению исходящих соединений, обновлению библиотек и стоимости.

## Edge, offsite, мониторинг, smoke

После разрешения DNS/TLS применить [Caddyfile](../../deploy/Caddyfile.production):
канонический www, apex→www 308, HTTPS→loopback4180. Доверять X-Forwarded-Proto
можно только при закрытом доступе к backend и доверенном edge. TLS/удалённый
хост этим локальным прогоном не проверены.

Offsite запускается дополнительным `docker-compose.production.offsite.yml` и
отдельным `OFFSITE_ENV_PATH` (только backup credentials). Используется rclone crypt:
`BACKUP_CRYPT_PASSWORD`/`BACKUP_CRYPT_SALT` — obscured значения из защищённого
создания rclone config, не просто открытые пароли. Ключи хранить отдельно от bucket.
Настроить bucket lifecycle/retention, ограниченные права и реальный download/restore.
Локальная retention — 14 дней; offsite lifecycle отдельно проверяется у провайдера.

Мониторинг — существующие [README](../../monitoring/README.txt) и
[runbook](../../monitoring/RUNBOOK.txt). Для новой топологии overlay
`monitoring/compose.production.yml`; внешний monitoring network:
`MONITORING_APP_NETWORK=glado-production_private`. Сгенерировать конфигурацию
`scripts/prepare_monitoring.py`, согласовать один metrics-token с app; PostgreSQL
exporter получает отдельную monitor-role. Привязать реальные имена backup volumes,
проверить targets и тестовый alert. Не публиковать Grafana/Prometheus наружу.
Пороги: queue oldest>120 s/рост 5 min, beat age>180 s, container memory>80%,
disk<20%, backup>25 h, offsite/restore overdue, WB401/403/429, бюджет>80%/100%.

Smoke: `/` и три документа без JS; случайный URL404; private shells noindex;
register→реальная почта→verify→login→read/sync→непустой отчёт→preview→проверенное
изменение; sandbox bank отдельно. Проверить heartbeat, очередь, квоты/роли,
отсутствие токенов в логах, исходящие расходы и доставку аварийного сообщения.

## Откат и восстановление

Перед миграцией сохранить проверенную копию и манифест. Для отката закрыть входящую запись, остановить единственный beat, дождаться завершения или учесть незавершённые операции, остановить worker и web, вернуть **оба** прежних image digest, поднять web и workers,
повторить smoke. Новые миграции добавляют поля/таблицу; обратную миграцию с потерей
аналитики автоматически не выполнять. Старый код должен быть проверен на этой схеме.

При повреждении данных: maintenance, остановить писателей, восстановить архив в
**другую** БД, сверить checksum/строки/деньги/токены/вход и только затем отдельно
согласовать переключение DB_NAME. Возврат образа не восстанавливает БД.
RPO-цель 24 h, RTO-цель 2 h — цели для реального хоста, не измеренный SLA.
Локальный проверенный drill: `scripts/release_restore_drill.py`; он жёстко ограничен
симулятором. Для настоящих данных его fixture-часть неприменима.
