GlaDO — WB API simulator and end-to-end sandbox

Scope
-----
The simulator implements the 32 method/route contracts currently consumed by
GlaDO: seller identity, product cards and media, prices and upload history,
advertising campaigns/bids/statistics, orders/sales/stocks, warehouse analytics,
sales funnel and downloadable ZIP/CSV reports, search queries, feedback, public
search/card details, and seller HTML. The registry is wb_simulator/contracts.py.
The application is independent of Django and uses only Python's standard library.
Fixtures and control operations make behaviour deterministic and extensible.

Quick start from the backend repository
--------------------------------------
1. Install backend requirements in your Python environment.
2. In the sibling frontend repository: npm ci
3. In the frontend repository: npx playwright install chromium
4. From the backend: python scripts/run_wb_sim.py --test

The runner starts WB simulator :8099, isolated Django :8009, and Vite :4183,
applies migrations to a fresh SQLite database, seeds two cabinets, verifies the
actual application clients including Chromium/DrissionPage, and runs Playwright
on desktop and mobile. It stops its own processes when finished, including failures.
Chromium/Chrome must also be available to DrissionPage. Set CHROME_PATH to its
executable (Windows default: installed Google Chrome; Linux: /usr/bin/chromium).

For interactive exploration: python scripts/run_wb_sim.py --serve
Open http://127.0.0.1:4183
Login: wb-sim / Glado-Simulator-123!
Read-only team member: wb-sim-viewer / Glado-Simulator-123!
The credentials are exclusively for the isolated test database.
The interactive database is retained under .wb-sim/development.

Options: --frontend PATH, --node PATH, --backend-port 8009,
--frontend-port 4183, --sim-port 8099.
For faster repeat runs, --database-template .wb-sim/<previous-run>/glado.sqlite3
copies a previous isolated database and reseeds it; the source is unchanged.
Use the default fresh database for release checks.

Artefacts
---------
Each automated run has its own .wb-sim/run-<timestamp>/ directory with Django
and simulator databases, backend/frontend/simulator logs, integration-results.json,
Playwright HTML/JSON reports, screenshots, and failure traces.
The runner exports wb-request-journal.json, recording host, method, path, seller,
response status and request body; Authorization headers are excluded.
The control key is stored in control-key.txt in the ignored run directory.

Standalone simulator
--------------------
Set WB_SIMULATOR_CONTROL_KEY to a test key of at least 16 characters.
python -m wb_simulator.server --host 127.0.0.1 --port 8099
State survives restarts in .wb-sim/simulator.sqlite3.
Routes: /health/, /contracts, /wb/<original-WB-host>/<original-path>.
Use wb_simulator.tokens.issue_token(9001) to generate a synthetic JWT.
Cabinets 9001 and 9002 have separate goods/campaigns/feedback/upload histories.
Scope bits, read-only credentials and token expiry are checked.
Unknown routes return 404; invalid/foreign writes return 400 without partial price
or bid mutations. Price and bid amounts use the WB units expected by the clients.
Uploaded media are published byte for byte; stock fixtures include two sizes,
available quantity and separate transit quantities. Mock images meet 700x900.

Controls (header X-Simulator-Key)
--------------------------------
GET  /__control/state
GET  /__control/journal
GET  /__control/financial-report?seller=9001
POST /__control/reset                body {}
POST /__control/scenario             body {"seller":"9001","html_mode":"delayed"}
POST /__control/scenario             body {"upload_mode":"pending"}
POST /__control/tick                 body {}
POST /__control/fault                body {"path":"/api/v1/seller-info","status":429,"count":1}
POST /__control/fault                body {"path":"/api/v1/seller-info","status":200,"malformed":true}

Upload modes: applied, pending (tick applies), rejected, quarantine.
HTML modes: normal, delayed (JavaScript renders cards), empty, blocked,
loading, malformed (changed DOM selectors). The saved HTML template is
wb_simulator/templates/seller.html; prices follow the current simulator state.
Fault status values: 400, 401, 403, 429, 500, 503, 200; count 1..10.
Optional method/seller fields narrow the fault to one request type/cabinet.
The financial fixture is an export file consumed by GlaDO's existing import;
financial-report import does not introduce a new live WB API client.

Production-like isolated stack
-------------------------------
Set WB_SIMULATOR_CONTROL_KEY to a test key of at least 16 characters.
docker compose -f docker-compose.wb-sim.yml up --build -d
The Compose project glado-wb-sim has its own PostgreSQL volumes, Redis,
Gunicorn web, Chromium/Celery worker, WB simulator and built frontend/Nginx.
Only loopback ports 4183/8009/8099 are exposed. The runtime network is internal,
without Internet egress; it does not join production networks or databases.
For a remote server, forward those ports through SSH or a private tunnel.
docker compose -f docker-compose.wb-sim.yml exec web python manage.py verify_wb_sim

To run the same browser scenarios against this stack from the frontend folder:
set WB_SIM_E2E=1, PLAYWRIGHT_BASE_URL=http://127.0.0.1:4183,
WB_SIMULATOR_URL=http://127.0.0.1:8099, WB_SIMULATOR_CONTROL_KEY=<same key>,
WB_SIM_REPORT_DIR=<absolute output directory>; then run
npx playwright test --config playwright.wb-sim.config.js
Use a fresh isolated database/state for repeat mutation scenarios; retained
orders/plans/cooldowns deliberately preserve real application behaviour.
docker compose -f docker-compose.wb-sim.yml down stops only this test stack.

Isolation and extension
-----------------------
Normal production settings do not install the simulator Django app.
Set WB_SIMULATOR_URL only in dedicated test settings. This explicitly routes
sync, async, A/B/media and public/DOM clients through the simulator.
Real WB credentials are refused by the simulator transport; synthetic credentials
are refused when simulator mode is disabled. External media downloads and
cross-origin redirects are blocked in this mode.
wb_simulator.settings always loads its bundled empty.env; the one-command runner
overrides database/cache/encryption/broker settings and uses mock credentials.
Local mode uses SQLite and Celery eager execution; Compose uses PostgreSQL and
real Redis queues. These are distinct validation levels.

For a new WB method: add a contract to contracts.py, a dispatch handler in
server.py, representative fixtures, and an actual-client integration check.
python -m unittest wb_simulator.tests -v checks every registered route,
mutations, permissions, persistence, media publication and transport isolation;
it also scans the project's WB URL constants to detect missing contracts.

The fidelity target is the WB surface actually used by this project and its
failure/reconciliation paths. Live WB behaviour, anti-bot controls, market data,
and upstream API changes require separate verification with a test WB account.

Большой учебный магазин
-----------------------

Из каталога glado с установленными зависимостями Django и соседним glado-frontend

python scripts/run_wb_sim.py --serve --scale --frontend-port 4185 --backend-port 8015 --sim-port 8098

Откройте http://127.0.0.1:4185/ под учебной записью wb-sim с паролем Glado-Simulator-123!
В этой локальной базе нет клиентских токенов. Генератор использует один учебный кабинет
9001 с 1500 артикулами 310000–311499, двумя размерами, 30 рекламными кампаниями,
четырьмя складами и 4500 отзывами. Тестовые цены, скидки, конверсия, отмены и возвраты
зависят от артикула и даты. У части товаров себестоимость приводит к убытку.

При первом запуске генератор заполнит 365 завершённых дней в .wb-sim/scale-1500.
В базе хранятся 547500 строк по датам и товарам. Отдельные заказы и продажи создаются
по запросу из той же модели. Годовой объём предзагружен локально, сроки ответа
внешнего сервиса и скорость импорта всей истории из WB такой прогон не проверяет.
Стенд запускается с локальной SQLite и синхронными задачами. Повторный запуск
сохраняет историю. Команда --test использует отдельный небольшой контрольный набор.

Для сверки запущенного стенда в другом терминале выполните

python scripts/verify_large_store.py --annual

Будут проверены крайние товары, кампании, границы годового отчёта, суммы,
соответствие дат при сравнении, прибыли и убытки. Флаг --annual дополнительно
запускает расчёт экономики всех товаров за весь год. Для симуляции HTTP 429,
ошибок ответа и задержек используйте раздел Controls выше.
