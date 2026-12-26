# Окружения и границы

## Действующая редакция 17.12.2026

[Решение по каждому этапу](RELEASE_GATES.md) · [Протокол и запуск примера](PRODUCTION_TEST_REPORT.md) · [Действия владельца](OWNER_ACTIONS.md) · [Условия обработки данных](../commercial/LEGAL_HARDENING.md).

Доступно локальное демо без контактов. Регистрация, внешний пилот, запись в WB, публичный сбор и приём денег закрыты. Для проверки есть два новых независимых проекта Docker — glado-release-market-prod1217 на 127.0.0.1:43919 и учебный glado-release-market-1217 на 127.0.0.1:43918. Контрольные ревизии в [манифесте](evidence/release-1217.json).

---

## Архив предыдущей проверки

Следующие сведения относятся к предыдущей редакции. Для запуска действует решение от 17.12.2026 выше.

| Контур | Данные и конфигурация | Разрешённые действия |
|---|---|---|
| Local release simulator | `glado-release-acceptance-20261216`; PG16.15, Redis, Gunicorn, Celery, beat, SMTP capture; учебные WB-токены, отдельные volumes | Воспроизводимые тесты, искусственные ошибки/завершение процессов, fixture-платежи без банка |
| Local fresh production configuration | `glado-release-fresh-20261216`; новая БД, отдельная app role и случайные ключи; private env вне Git | Миграции, security audit, запуск production-образов; без реальных WB/SMTP/банка |
| Stage | Пока не выделен; новый набор секретов и отдельная БД/домен | После согласования хоста: TLS, SMTP/offsite, согласованный WB и банковский sandbox |
| Production | Новый пустой контур, без переноса данных | Выкладка только после gates и отдельного разрешения; расходы/рассылки/реклама не запускались |

Preview: `http://127.0.0.1:4183/`. Порт доступен только на этом компьютере.
Базы, брокер и web находятся во внутренней Docker-сети; frontend имеет отдельную
сеть для loopback-порта. Отдельная production egress-сеть нужна для разрешённых
провайдеров; PostgreSQL/Redis наружу не публикуются.

`scripts/prepare_fresh_environment.py` отказывается перезаписывать файлы.
`app.env`/`database.env` — приватные файлы 0600; выводить `docker compose config`
с ними нельзя, используется `config --quiet`. На Windows ограничить ACL каталога;
POSIX chmod сам по себе не доказывает ограничение Windows ACL.

Production build использует `Dockerfile.production.dockerignore`: исключены env,
Git, симулятор, тесты, фикстуры, артефакты и локальные helper с тестовыми ключами.
Не использовать обычный development compose для production.
