## Инструкция по запуску приложения

1.  **Убедитесь, что у вас установлен Docker и Docker Compose.**

2.  **Создайте файл .env в корне проекта с данными для settings, PostgerSQL и Redis.**

3.  **Склонируйте репозиторий:**

    ```bash
    git clone https://github.com/mrMaks2/glado.git
    ```

4.  **Запустите проект с помощью команды:**

    ```bash
    docker-compose up --build
    ```

5.  **После запуска контейнеров, выполните миграции для применения изменений в базе данных:**

    ```bash
    docker-compose exec web python manage.py migrate
    ```

6.  **Создание суперпользователя:**

    ```bash
    docker-compose exec web python manage.py createsuperuser
    ```

## Мониторинг

Prometheus, Grafana, метрики Celery/PostgreSQL/Redis и подготовленные Telegram-алерты:
[инструкция запуска и настройки](monitoring/README.txt).
Отправка в Telegram по умолчанию отключена; CI/CD не изменяется.

## Видеоинструкция

Пользовательская инструкция с русской озвучкой, субтитрами и эталонными кадрами снята на отдельном
учебном контуре. [Сборка и точечное обновление инструкции](video_guide/README.txt).
Сценарий, действия браузера и карта зависимостей хранятся в `video_guide/`;
готовое видео — в соседнем каталоге `GlaDO_video_guide`.
