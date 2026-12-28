# Протокол защиты и проверок (этап 13)

Исходная ревизия b40f2b0. Для каждого шага указан diff и способ воспроизведения. Команды выполнять в изолированной локальной БД/контуре. Авторизованные запросы используют тестовый Bearer-токен из локального входа, не реальный секрет. Нагрузка не направлялась на Render.

## 1. Rate limiting
```bash
git diff b40f2b0 -- backend/floraplan/rate_limit.py backend/floraplan/main.py backend/tests/test_rate_limit.py
cd backend
pytest -q tests/test_rate_limit.py
# Для проверки общего хранилища поднять тестовый Redis и задать TEST_RATE_LIMIT_REDIS_URL.
# Из доверенного loopback:
for i in $(seq 1 31); do
  curl -s -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $TOKEN" -H 'X-Forwarded-For: 203.0.113.50' "http://127.0.0.1:8000/api/inventory/batches?limit=100"
done
```
Фактически: 30 × 200, 1 × 429; следующий ответ 429 с Retry-After: 3 (до конца окна). Для цепочки XFF и поддельного заголовка от недоверенного peer отдельные тесты. Redis проверяется в CI сервисом Redis 7.

## 2. Ограничения
```bash
git diff b40f2b0 -- backend/floraplan/request_limits.py backend/floraplan/db.py backend/floraplan/api
curl -i 'http://127.0.0.1:8000/api/health?limit=100000'
pytest -q tests/test_security_headers_and_bounds.py
```
Проверено: 422 до SQL; PostgreSQL должен показать SHOW statement_timeout = 30s и SHOW lock_timeout = 5s. Контракт страницы описан в OpenAPI. Пагинация не должна менять итоги агрегатов; в журнале страниц показываются строки текущей страницы.

## 3. OWASP A01
```bash
git diff b40f2b0 -- backend/floraplan/api frontend/src/App.tsx
curl -i -H "Authorization: Bearer $ORDINARY_TOKEN" http://127.0.0.1:8000/api/admin/users
curl -i -H "Authorization: Bearer $ORDINARY_TOKEN" http://127.0.0.1:8000/api/admin/settings
```
Ожидается/проверено 403. Вызов без токена — 401. Прямой вызов API вместо скрытого меню не обходит проверку.
- Подмена oid у менеджера назначенной чужой точки: GET журнала не содержит чужой заказ; POST cancel → 403; запрос чужой партии по location_id → 403. Тест test_assigned_manager_cannot_read_or_change_foreign_location_order. Ключ канала А + номер заказа канала Б → 404, повтор номера с иным содержимым → 409, резерв на дату доставки не может использовать просроченный остаток. Два параллельных покупателя не превышают складской остаток.

## 4. Секреты
```bash
git ls-files '*/.env' '.env' '**/secret.key'
git grep -IlE -e '-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}|AKIA[A-Z0-9]{16}' -- .
```
До фиксации этого документа скан не нашёл отслеживаемых .env/secret.key или совпадений указанных форматов в текущем дереве. Эвристика, не доказательство отсутствия всех секретов или утечек во всей истории. В workflow штатный GITHUB_TOKEN для артефактов, Render ключи не обнаружены. Настройки Render в SECURITY.md; без DNS-изменений.

## 5–6. Валидация и заголовки
```bash
git diff b40f2b0 -- backend/floraplan/http_security.py backend/floraplan/request_limits.py backend/tests/test_security_headers_and_bounds.py deploy
pytest -q tests/test_security_headers_and_bounds.py tests/test_http_security.py
curl -sD - -o /dev/null http://127.0.0.1:8000/api/health
```
Проверены CSP, HSTS через доверенный HTTPS proxy, отсутствие HSTS на локальном HTTP и у поддельного XFP, единственность заголовка, nonce Swagger, отсутствие текста исключения в 500, корректный 401 для SQL-подобного логина. Политика позволяет React-стили, не позволяет inline JS.

## 7. Lock-файлы
```bash
git diff b40f2b0 -- backend/pyproject.toml backend/requirements-runtime-linux.lock backend/requirements-dev-linux.lock .github/workflows/security.yml
cd backend
pip install --require-hashes -r requirements-dev-linux.lock
pip install --no-deps -e .
pip-audit --disable-pip --no-deps --require-hashes -r requirements-runtime-linux.lock
pip-audit --disable-pip --no-deps --require-hashes -r requirements-dev-linux.lock
```
FastAPI 0.169.1, Starlette 1.11.2, PyJWT 2.15.1 и python-multipart 0.0.37 заменили прежние версии с известными уязвимостями. pytest обновлён до 9.0.3.
Runtime-аудит: известных уязвимостей в проверенном lock-файле нет.

## 8. Locust
Запуск: в отдельной среде pip install locust==2.48.0, локальный API с тестовой БД и авторизованным пользователем director. Установить LOAD_TOKEN и LOAD_PATH="/api/inventory/batches?limit=100", LOAD_COUNTS="../status-counts.json"; далее:
```bash
locust -f tests_load/locustfile.py --headless -u 120 -r 30 -t 20s --host http://127.0.0.1:8000 --csv ../local-load --only-summary
```
Фактически, 120 виртуальных пользователей, один IP, локальная SQLite, базовые справочники и тестовый пользователь: **4031 запросов; 3971 HTTP 429 (98.51%); 60 HTTP 200; 0 HTTP 5xx; RPS 203.54; p99 30 мс**. Тест начат перед границей окна, поэтому разрешено 30 запросов в каждом из двух окон, не 60 за одно. 429 включены в RPS/p99, это измерение ответа защитного слоя, не бенчмарк БД/ML.

## Предметные ограничения: онлайн-заказ и срок годности

- Резерв атомарен, конкурирующие операции не могут продать один остаток дважды; при недостатке свежего товара возвращается 409 либо явно разрешённый предзаказ. Срок годности партии должен быть строго позже доставки. Перед отгрузкой свежесть проверяется повторно.
- Повтор запроса с совпадающим идентификатором, каналом и содержимым идемпотентен; изменённая корзина, доставка или покупатель до обезличивания дают конфликт. Межканальный доступ запрещён. Хеш корзины не включает персональные данные. Миграция 0006 добавляет nullable fingerprint без изменения исторических заказов.
- Перепланирование доставки/резерва разрешено только для reserved/preorder; атомарно освобождает старый резерв и проверяет новую дату, сохраняя исходную цену. При нехватке и без разрешения предзаказа транзакция откатывается. Недействующая точка, неверные количества, несовпадающие штрихкод и ID отклоняются.

Проверка: `pytest -q tests/test_shop.py tests/test_auth_admin.py`; UI-сценарии в `tests_e2e/test_ui_flows.py`. Сценарная тестовая БД не заменяет фактические розничные данные для прогноза ML.

## Итог локальных проверок (28.12.2026)

- Python 3.12: `pytest -q tests` — 133 passed, 1 skipped. Пропущен тест внешнего Redis (сервис предусмотрен в CI).
- `npm run build`: успешно, проверка типов TypeScript и Vite.
- `pytest -q tests_e2e` с Chromium headless shell: 10 passed.
- `pip-audit` runtime и dev: Оба lock-аудита: No known vulnerabilities found; код 0.
- PostgreSQL/Redis, Docker, Basic и ML проверяются в отдельных заданиях CI. Результаты CI не подменены локальными.

## Публикация
```bash
git diff --check
git log -1 --format='%h %an <%ae>'
git rev-parse origin/main
curl -fsS https://floraplan-demo.onrender.com/api/health
```
Фактические результаты CI и SHA публичного деплоя сверяются отдельно после push.
