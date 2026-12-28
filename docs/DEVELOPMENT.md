# Разработка и диагностика

Node 22 и Python 3.12 (CI); PostgreSQL 16 / Redis 7 на стенде. Linux lock-файлы содержат точные версии и hashes. Windows следует [README](../README.md) и закреплённым зависимостям соответствующей платформы. Отдельный devcontainer не настроен: существующий Compose для полной системы остаётся штатным путём.

```bash
cd backend
python -m venv .venv
. .venv/bin/activate
pip install --require-hashes -r requirements-dev-linux.lock
pip install --no-deps -e .
pytest -q
# Использовать только выделенный PostgreSQL TEST, куда тесты создают и удаляют временные fp_test_* БД.
# FLORAPLAN_TEST_DATABASE_URL=postgresql+psycopg://user:pass@127.0.0.1:5432/postgres pytest -q
cd ../frontend
npm ci --no-fund --no-audit
npm run build
cd ../backend
python -m playwright install chromium
pytest -q tests_e2e
```

Архитектура: React страницами заказа/прогноза → FastAPI API (`backend/floraplan/api`) → доменные сервисы `services/purchasing,forecasting,inventory,shop` → SQLAlchemy (`models.py`, миграции Alembic) → SQLite/PostgreSQL. Планировщик `scheduler.py` вызывает те же сервисы независимо, журнал кода JSONL и бизнес-аудит разделены. `research/` — вне операционного расчёта, `editions/basic/` запускается отдельно. Диаграммы: [архитектура UML](../reports/architecture.md).

Локально ручной прогноз — `floraplan forecast`, read-only диагностика — `floraplan backtest --end YYYY-MM-DD` на выделенном snapshot. При тесте scheduler отключить внешние сети, использовать заглушки, проверить job.failed, /api/health и дату успешного прогона. Для обновления схемы использовать команды CLI только на резервной копии/временной БД до согласования. [Runbook](PLANNING_RUNBOOK.md), [reproduce](REPRODUCE.md).

Интерфейс сегодня русский (Ant Design ru_RU, dayjs ru, денежное форматирование ru-RU); английский README не является английской локализацией. Полноценный переключатель локали, региональные валюты/часовые пояса, screen-reader/клавиатурный аудит и независимая проверка WCAG AA не выполнены. Не заявлять соответствие; при новых компонентах использовать семантические элементы, видимый фокус, подписи и не передавать смысл только цветом.
