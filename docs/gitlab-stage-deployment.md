# Stage-деплой через GitLab CI/CD

Оба проекта собираются в GitLab Container Registry при каждом push в ветку
`develop`. После успешной проверки новый образ автоматически разворачивается
на stage-сервере.

## 1. Общие переменные группы

Добавьте эти переменные в группе `Glado SYSTEM`:
`Settings → CI/CD → Variables`. Для всех переменных включите `Protect variable`.
На тарифе GitLab Free оставьте Environment scope равным `*`: произвольные
environment scopes доступны на платных тарифах. Ветка `develop` также должна
быть защищенной.

| Переменная | Тип | Пример / назначение |
| --- | --- | --- |
| `DEPLOY_HOST` | Variable | IP или DNS stage-сервера |
| `DEPLOY_PORT` | Variable | `22` |
| `DEPLOY_USER` | Variable | пользователь Linux с доступом к Docker |
| `DEPLOY_ROOT` | Variable | `/opt/glado-stage` |
| `STAGE_URL` | Variable | `https://stage.glado.systems` |
| `SSH_PRIVATE_KEY` | File | приватный ключ для CI |
| `SSH_KNOWN_HOSTS` | File | результат локального `ssh-keyscan -H SERVER` |

Пользователю `DEPLOY_USER` нужны права выполнять `docker` и
`docker compose` без интерактивного ввода пароля.

Для многострочных File-переменных выберите Visibility `Visible`: режим Masked
принимает только однострочные значения с ограниченным набором символов.
Доступ из pipeline незакрытых веток блокируется флагом `Protect variable`.

## 2. Переменная backend-проекта

В проекте backend создайте переменную:

- Key: `BACKEND_ENV_FILE`
- Type: `File`
- Environment scope: `*` на GitLab Free
- Visibility: `Visible`
- Protect variable: включено

Значение сформируйте по [.env.example](../.env.example). Это единый runtime
env-файл контейнеров Django, Celery и PostgreSQL. Не добавляйте его в Git.

Обязательно замените все `replace-with-*` и проверьте:

- `DB_PASSWORD` и `POSTGRES_PASSWORD` имеют одинаковое значение;
- `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `FRONTEND_URL` и `DOMAIN_NAME`
  указывают на настоящий stage-домен;
- `S3_BUCKET_NAME=glado-stage-media`;
- `S3_ACCESS_KEY_ID` и `S3_SECRET_ACCESS_KEY` — статический ключ сервисного
  аккаунта Yandex Cloud;
- сервисному аккаунту назначена роль `storage.editor` именно на бакет
  `glado-stage-media` (глобальные `editor`/`admin` не нужны);
- бакет закрыт для публичного чтения, поэтому
  `S3_QUERYSTRING_AUTH=True`.

Новый Django `SECRET_KEY` можно создать командой:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(64))"
```

Ключ для `FIELD_ENCRYPTION_KEY`:

```powershell
docker compose exec web python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

## 3. Переменная frontend-проекта

В frontend-проекте добавьте:

| Переменная | Тип | Значение |
| --- | --- | --- |
| `FRONTEND_PORT` | Variable | `80` или свободный порт stage-сервера |

Frontend не содержит секретов и обращается к API через тот же домен. Адрес
backend внутри Docker-сети задан как `http://web:8000`.

Stage compose публикует обычный HTTP-порт. Для HTTPS направьте внешний
Nginx/Caddy/load balancer на `FRONTEND_PORT` и передавайте
`X-Forwarded-Proto: https`. Если TLS-прокси пока нет, временно используйте
`http://` в `STAGE_URL`, `FRONTEND_URL` и `CSRF_TRUSTED_ORIGINS`, а
`SECURE_SSL_REDIRECT`, `SESSION_COOKIE_SECURE` и `CSRF_COOKIE_SECURE` задайте
как `False`.

## 4. Подготовка GitLab

1. В обоих проектах включите Container Registry.
2. Создайте защищенную ветку `develop` и назначьте ее default branch.
3. Оставьте `master` защищенной веткой для будущего production.
4. Сначала запустите pipeline backend, затем frontend.

Встроенные переменные `CI_REGISTRY`, `CI_REGISTRY_IMAGE`,
`CI_REGISTRY_USER` и `CI_REGISTRY_PASSWORD` GitLab добавляет самостоятельно.
Создавать их вручную не нужно.

## 5. Что выполняют pipeline

Backend:

1. запускает `manage.py check`, проверку миграций и тесты;
2. собирает образ и публикует теги commit SHA и `develop`;
3. копирует compose и защищенный env-файл на сервер;
4. применяет миграции, собирает admin static и перезапускает web/worker/beat.

Frontend:

1. выполняет production-сборку Vite;
2. собирает nginx-образ и публикует его в Registry;
3. обновляет frontend-контейнер на stage.

Оба compose-проекта используют внешнюю сеть `glado-stage-network`. Pipeline
создает ее автоматически, если ее еще нет.
