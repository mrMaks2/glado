# Полная инструкция по первому stage-деплою в GitLab

Итоговая схема веток:

```text
develop  → тесты → Docker images → автоматический stage-деплой
master   → один пустой commit, без файлов, резерв для будущего production
```

Git не поддерживает ветку совсем без commit, поэтому «пустой master» означает
ветку с одним пустым commit и нулём файлов.

Репозитории:

- backend: `https://gitlab.com/glado-system/glado.git`;
- frontend: `https://gitlab.com/glado-system/glado-frontend.git`.

## 1. Что уже подготовлено в проектах

В обоих проектах есть:

- `.gitlab-ci.yml`;
- production Dockerfile;
- `docker-compose.stage.yml`;
- сборка образов в GitLab Container Registry;
- автоматический deploy только из ветки `develop`.

Backend pipeline:

1. запускает Django check, проверку миграций и тесты;
2. собирает backend image;
3. публикует image с тегами commit SHA и `develop`;
4. записывает обычную GitLab Variable `APP_STG` во временный `.env`;
5. копирует compose и `.env` на stage-сервер;
6. запускает PostgreSQL, Redis, Django, Celery worker и Celery beat.

Frontend pipeline:

1. выполняет production-сборку Vite;
2. собирает nginx image;
3. публикует image в GitLab Container Registry;
4. обновляет frontend-контейнер на stage.

## 2. Подготовка `APP_STG` из текущего `dev.env`

В корне backend-проекта добавлен генератор:

```text
scripts/prepare-app-stg.ps1
```

Он берёт реальные секреты и настройки из локального `dev.env`, добавляет
недостающие stage/S3-параметры и создаёт локальный файл:

```text
C:\my_projects\glado\APP_STG.env
```

Файл попадает под правило `*.env` в `.gitignore` и не отправляется в Git.

Для повторной генерации выполните:

```powershell
Set-Location C:\my_projects\glado

powershell.exe -NoProfile -ExecutionPolicy Bypass `
  -File .\scripts\prepare-app-stg.ps1 `
  -StageUrl "https://stg.glado.systems" `
  -S3Bucket "glado-stage-media"
```

Если stage работает пока без HTTPS, используйте:

```powershell
-StageUrl "http://IP_ИЛИ_ДОМЕН"
```

Генератор сам установит cookie/redirect-параметры в `False`.

### Обязательные замены

Откройте локальный файл:

```powershell
notepad .\APP_STG.env
```

В текущем `dev.env` не заполнены ключи Т-Банка, а найденные на компьютере
старые Yandex-профили не имеют доступа к `glado-stage-media` — Object Storage
возвращает `403`. Поэтому перед добавлением переменной замените:

```dotenv
TBANK_TERMINAL_KEY='REPLACE_WITH_TBANK_TERMINAL_KEY'
TBANK_PASSWORD='REPLACE_WITH_TBANK_PASSWORD'
S3_ACCESS_KEY_ID='REPLACE_WITH_YANDEX_S3_ACCESS_KEY_ID'
S3_SECRET_ACCESS_KEY='REPLACE_WITH_YANDEX_S3_SECRET_ACCESS_KEY'
EMAIL_HOST='REPLACE_WITH_SMTP_HOST'
EMAIL_HOST_USER='REPLACE_WITH_SMTP_USER'
EMAIL_HOST_PASSWORD='REPLACE_WITH_SMTP_PASSWORD'
DEFAULT_FROM_EMAIL='REPLACE_WITH_FROM_EMAIL'
```

Для S3 используйте статический ключ сервисного аккаунта, которому на бакет
`glado-stage-media` назначена роль `storage.editor`.

После замены проверьте, что плейсхолдеров больше нет:

```powershell
Select-String -Path .\APP_STG.env -Pattern "REPLACE_WITH_"
```

Команда не должна ничего вывести.

Скопировать всё содержимое в буфер обмена:

```powershell
Get-Content .\APP_STG.env -Raw -Encoding UTF8 | Set-Clipboard
```

### Что содержит `APP_STG`

В локальном файле подготовлены 50 runtime-переменных приложения:

```text
SECRET_KEY
DEBUG
DJANGO_SETTINGS_MODULE
ALLOWED_HOSTS
CSRF_TRUSTED_ORIGINS
FRONTEND_URL
DOMAIN_NAME

EMAIL_BACKEND
EMAIL_HOST
EMAIL_PORT
EMAIL_HOST_USER
EMAIL_HOST_PASSWORD
EMAIL_USE_TLS
EMAIL_USE_SSL
EMAIL_TIMEOUT
DEFAULT_FROM_EMAIL
PASSWORD_RESET_TIMEOUT
AUTH_EMAIL_RATE_LIMIT_SECONDS
AUTH_EMAIL_IP_LIMIT

DB_NAME
DB_USER
DB_PASSWORD
DB_HOST
DB_PORT
POSTGRES_DB
POSTGRES_USER
POSTGRES_PASSWORD

REDIS_HOST
REDIS_PORT
REDIS_DB
REDIS_URL
CACHE_REDIS_URL
CELERY_WORKER_CONCURRENCY

FIELD_ENCRYPTION_KEY
TBANK_TERMINAL_KEY
TBANK_PASSWORD

S3_ENABLED
S3_BUCKET_NAME
S3_ENDPOINT_URL
S3_REGION_NAME
S3_ACCESS_KEY_ID
S3_SECRET_ACCESS_KEY
S3_QUERYSTRING_AUTH
S3_QUERYSTRING_EXPIRE
S3_CACHE_CONTROL

SECURE_SSL_REDIRECT
SESSION_COOKIE_SECURE
CSRF_COOKIE_SECURE
JWT_ACCESS_MINUTES
JWT_REFRESH_DAYS
```

CI-доступ к серверу (`DEPLOY_HOST`, SSH-ключ и т. п.) намеренно не включён в
`APP_STG`: эти значения нужны самому GitLab Runner до создания серверного
`.env` и поэтому задаются отдельными CI/CD Variables.

## 3. Создание обычной GitLab Variable `APP_STG`

Откройте backend-проект:

```text
Glado SYSTEM / glado
Settings → CI/CD → Variables → Add variable
```

Заполните форму:

| Поле | Значение |
| --- | --- |
| Type | `Variable (default)` |
| Environments | `All (default)` |
| Visibility | `Visible` |
| Protect variable | включено |
| Expand variable reference | выключено |
| Key | `APP_STG` |
| Value | всё содержимое локального `APP_STG.env` |
| Description | `Stage runtime environment for backend` |

`APP_STG` — обычная многострочная переменная, не File variable.

Visibility должна быть `Visible`, потому что GitLab не разрешает маскировать
произвольные многострочные значения. Pipeline нигде не печатает `APP_STG` в
лог, записывает её через `printf` во временный файл с закрытыми правами и
удаляет этот файл после job.

Критически важно:

- включить `Protect variable`;
- защитить ветку `develop`;
- выключить `Expand variable reference`, иначе символ `$` внутри пароля может
  быть воспринят как ссылка на другую GitLab Variable;
- не включать настройку показа вручную заданных pipeline variables.

## 4. Общие GitLab Variables для двух проектов

Лучше добавить их один раз на уровне группы:

```text
Glado SYSTEM
Settings → CI/CD → Variables
```

Тогда backend и frontend унаследуют одинаковые значения.

### Обычные Variable

| Key | Пример | Назначение |
| --- | --- | --- |
| `DEPLOY_HOST` | `stg.glado.systems` | адрес Linux-сервера |
| `DEPLOY_PORT` | `22` | SSH-порт |
| `DEPLOY_USER` | `deploy` | SSH-пользователь с доступом к Docker |
| `DEPLOY_ROOT` | `/opt/glado-stage` | корень stage-развёртывания |
| `STAGE_URL` | `https://stg.glado.systems` | ссылка в GitLab Environment |

Для каждой:

- Type: `Variable (default)`;
- Environments: `All (default)`;
- Visibility: `Visible`;
- Protect variable: включено;
- Expand variable reference: выключено.

### File variables для SSH

Только SSH-данные остаются File variables, потому что команды `ssh` и `scp`
ожидают путь к файлу:

| Key | Type | Value |
| --- | --- | --- |
| `SSH_PRIVATE_KEY` | `File` или `Variable` | приватный SSH-ключ deploy-пользователя |
| `SSH_KNOWN_HOSTS` | `File` или `Variable` | содержимое файла `known_hosts` |

Рекомендуемый тип — `File`, но pipeline также поддерживает обычные
многострочные `Variable`. Перед использованием значения записываются во
временные файлы, CRLF преобразуется в LF, а приватный ключ проверяется через
`ssh-keygen`.

Настройки:

- Environments: `All (default)`;
- Visibility: `Visible`;
- Protect variable: включено;
- Expand variable reference: выключено.

### Переменная только frontend-проекта

В проекте `glado-frontend` добавьте:

| Key | Type | Value |
| --- | --- | --- |
| `FRONTEND_PORT` | Variable | `8080` |

Frontend публикуется только на `127.0.0.1:8080`. Внешний Nginx занимает
порты `80/443` и направляет запросы на этот локальный адрес. Порт 8080 не
нужно открывать в firewall.

Переменные `CI_REGISTRY`, `CI_REGISTRY_IMAGE`, `CI_REGISTRY_USER`,
`CI_REGISTRY_PASSWORD` и `CI_COMMIT_SHA` создавать не нужно: GitLab
предоставляет их автоматически.

## 5. Подготовка SSH-доступа

На локальном компьютере создайте отдельный deploy-ключ:

```powershell
ssh-keygen -t ed25519 `
  -C "gitlab-glado-stage" `
  -f "$HOME\.ssh\glado_stage_deploy"
```

Для неинтерактивного CI ключ должен быть без passphrase.

Добавьте публичный ключ на сервер:

```powershell
Get-Content "$HOME\.ssh\glado_stage_deploy.pub"
```

Скопируйте строку на сервер в:

```text
/home/deploy/.ssh/authorized_keys
```

На сервере установите права:

```bash
chmod 700 ~/.ssh
chmod 600 ~/.ssh/authorized_keys
```

Проверьте вход:

```powershell
ssh -i "$HOME\.ssh\glado_stage_deploy" deploy@STAGE_SERVER
```

Содержимое для `SSH_PRIVATE_KEY`:

```powershell
Get-Content "$HOME\.ssh\glado_stage_deploy" -Raw | Set-Clipboard
```

Создайте known_hosts:

```powershell
ssh-keyscan -H STAGE_SERVER |
  Set-Content "$env:TEMP\glado_stage_known_hosts" -Encoding ascii

Get-Content "$env:TEMP\glado_stage_known_hosts" -Raw | Set-Clipboard
```

Не отключайте проверку SSH host key через `StrictHostKeyChecking=no`.

## 6. Подготовка stage-сервера

На сервере должны быть:

- Linux;
- Docker Engine;
- Docker Compose plugin (`docker compose`);
- пользователь из `DEPLOY_USER`, имеющий право запускать Docker без `sudo`;
- открытый SSH-порт;
- внешний Nginx на портах `80/443`; локальный `FRONTEND_PORT=8080`
  не открывается в firewall.

Проверка:

```bash
docker --version
docker compose version
docker ps
```

Если `docker ps` требует sudo:

```bash
sudo usermod -aG docker deploy
```

После этого выйдите из SSH-сессии и войдите заново.

Каталоги и общую сеть pipeline создаст автоматически:

```text
/opt/glado-stage/backend
/opt/glado-stage/frontend
glado-stage-network
```

Если используется HTTPS, внешний Nginx/Caddy/load balancer должен направлять
запросы на frontend-контейнер и передавать:

```text
X-Forwarded-Proto: https
```

## 7. Отправка backend в GitLab

Сначала зафиксируйте последние изменения:

```powershell
Set-Location C:\my_projects\glado

git status
git add .
git commit -m "Настройка APP_STG и GitLab stage deployment"
```

Текущая локальная ветка `master` содержит код. Переименуйте её в `develop`:

```powershell
git branch -m master develop
```

Добавьте пустой GitLab-проект как remote:

```powershell
git remote add origin https://gitlab.com/glado-system/glado.git
git remote -v
```

Если `origin` уже существует:

```powershell
git remote set-url origin https://gitlab.com/glado-system/glado.git
```

Первый push делаем без запуска pipeline, потому что protected branch и
переменные ещё могут быть не настроены:

```powershell
git push --push-option=ci.skip -u origin develop
```

Создайте пустой `master`:

```powershell
git switch --orphan master
git commit --allow-empty -m "Initialize empty production branch"
git push --push-option=ci.skip -u origin master
git switch develop
```

Проверьте:

```powershell
git branch -vv
git status
```

## 8. Отправка frontend в GitLab

Frontend сейчас связан с GitHub через `origin`, поэтому сохраним этот remote
под именем `github`.

```powershell
Set-Location C:\my_projects\glado-frontend

git status
git add .
git commit -m "Настройка GitLab stage deployment"

git remote rename origin github
git remote add origin https://gitlab.com/glado-system/glado-frontend.git

git branch -m master develop
git push --push-option=ci.skip -u origin develop
```

Создайте пустой `master`:

```powershell
git switch --orphan master
git commit --allow-empty -m "Initialize empty production branch"
git push --push-option=ci.skip -u origin master
git switch develop
```

Проверьте remotes и ветки:

```powershell
git remote -v
git branch -vv
```

В результате:

- `origin` указывает на GitLab;
- `github` остаётся старым frontend remote;
- рабочая ветка — `develop`;
- GitLab `master` не содержит файлов.

## 9. Настройка веток в GitLab

После первого push выполните в каждом проекте:

```text
Settings → Repository
```

### Default branch

Установите:

```text
develop
```

### Protected branches

Защитите обе ветки:

`develop`:

- Allowed to merge: Maintainers;
- Allowed to push and merge: Maintainers или Nobody, если все изменения
  будут идти через Merge Request.

`master`:

- Allowed to merge: Maintainers;
- Allowed to push and merge: Nobody.

Protected-переменные доступны pipeline только защищённых веток. Если
`develop` не protected, deploy-job не увидит `APP_STG`, SSH-ключи и остальные
protected variables.

## 10. Первый запуск pipeline

Сначала запускайте backend:

```text
Glado SYSTEM / glado
Build → Pipelines → New pipeline
Run for branch: develop
```

Ожидаемые jobs:

```text
backend:test
backend:image
backend:deploy-stage
```

После успешного backend deploy запустите frontend:

```text
Glado SYSTEM / glado-frontend
Build → Pipelines → New pipeline
Run for branch: develop
```

Ожидаемые jobs:

```text
frontend:test
frontend:image
frontend:deploy-stage
```

В Container Registry обоих проектов появятся теги:

```text
<commit SHA>
develop
```

Для развёртывания используется неизменяемый тег commit SHA, а `develop`
остаётся удобным указателем на последний stage image.

## 11. Проверка после deploy

Подключитесь к серверу:

```powershell
ssh -i "$HOME\.ssh\glado_stage_deploy" deploy@STAGE_SERVER
```

Backend:

```bash
cd /opt/glado-stage/backend
docker compose --env-file .deploy.env ps
docker compose --env-file .deploy.env logs --tail=100 web
docker compose --env-file .deploy.env logs --tail=100 worker
docker compose --env-file .deploy.env logs --tail=100 beat
```

Проверка внутреннего health endpoint:

```bash
docker compose --env-file .deploy.env exec -T web \
  python -c "import urllib.request; print(urllib.request.urlopen('http://localhost:8000/health/').read().decode())"
```

Ожидаемый результат:

```json
{"status": "ok"}
```

Frontend:

```bash
cd /opt/glado-stage/frontend
docker compose --env-file .deploy.env ps
docker compose --env-file .deploy.env logs --tail=100 frontend
```

Проверка S3 из backend-контейнера:

```bash
cd /opt/glado-stage/backend

docker compose --env-file .deploy.env exec -T web \
  python manage.py shell -c "from django.core.files.base import ContentFile; from django.core.files.storage import default_storage; n=default_storage.save('deploy-check.txt', ContentFile(b'ok')); print(n); default_storage.delete(n)"
```

Команда должна создать и удалить `deploy-check.txt` без `403`.

## 12. Последующие обновления

Обычная работа ведётся в `develop`:

```powershell
git switch develop
git pull --ff-only origin develop

git add .
git commit -m "Описание изменения"
git push origin develop
```

Каждый push в `develop` автоматически:

1. запускает тесты;
2. собирает новый image;
3. публикует image в GitLab Registry;
4. обновляет stage-сервер.

`master` до подготовки production не трогайте. Позже production-релиз нужно
делать отдельным Merge Request из `develop` в `master` и отдельным production
deploy-job.

## 13. Частые ошибки

### `GitLab variable APP_STG is not configured`

- переменная создана не в backend-проекте;
- ветка `develop` не protected;
- у переменной включён scope, не совпадающий со `staging`;
- переменная названа не строго `APP_STG`.

### `APP_STG still contains placeholders`

В локальном `APP_STG.env` остались значения `REPLACE_WITH_*`. Замените их и
обновите GitLab Variable.

### S3 возвращает `403 Forbidden`

- статический ключ принадлежит другому сервисному аккаунту;
- аккаунту не назначена `storage.editor` на `glado-stage-media`;
- в `APP_STG` вставлена старая пара access/secret key;
- имя бакета указано неверно.

### Письма подтверждения или восстановления не приходят

- проверьте `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_USE_TLS` и `EMAIL_USE_SSL`;
- убедитесь, что `EMAIL_HOST_USER` и `EMAIL_HOST_PASSWORD` относятся к одному SMTP-аккаунту;
- адрес или домен из `DEFAULT_FROM_EMAIL` должен быть разрешён SMTP-провайдером;
- проверьте папку «Спам» и логи контейнера `web` на ошибки SMTP.

### Docker build-job не подключается к daemon

GitLab Runner должен поддерживать Docker-in-Docker. Для собственного Docker
Runner обычно требуется privileged mode.

### Deploy-job не видит SSH key

- `develop` не protected;
- File variable создана без финального перевода строки;
- приватный ключ защищён passphrase;
- `SSH_KNOWN_HOSTS` создан для другого адреса или порта.

### Redirect loop при HTTPS

Проверьте, что внешний reverse proxy передаёт
`X-Forwarded-Proto: https`, а в `APP_STG` используются одинаковые HTTPS URL в:

```text
CSRF_TRUSTED_ORIGINS
FRONTEND_URL
DOMAIN_NAME
```
