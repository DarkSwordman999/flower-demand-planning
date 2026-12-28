# Демонстрация интерфейса / UI walkthrough

Снимки и GIF получены из реального приложения на локальной изолированной SQLite-демобазе, версия кода `da0ef96`. Все демонстрационные данные вымышлены, не используются для оценки ML; внешние интеграции не задействованы. Размер каждого кадра 1440 × 900. Ранее сделанные скриншоты в README иллюстрируют отдельные примеры и могут отличаться по числам.

Captured directly from the actual application at revision `da0ef96` with an isolated local SQLite demo database. All demo data is fictional, not ML evaluation data; no external integrations are used. Each frame is 1440 × 900. Earlier screenshots illustrate separate examples and may show different values.

## Воспроизведение / Reproduction

Из корня проекта / From the repository root:

```bash
python -m pip install -e ./backend
python -m pip install playwright pillow httpx
python -m playwright install chromium
cd frontend
npm ci
npm run build
cd ..
python tools/capture_demo.py
```

Сценарий создаёт временную базу, запускает backend только на loopback, блокирует сетевые запросы браузера вне локального приложения и завершает сервер после захвата. Даты и суммы могут измениться при повторном запуске.

The script creates a temporary database, binds the backend to loopback, blocks browser requests outside the local app and stops the server after capture. Dates and amounts may vary on reruns.
