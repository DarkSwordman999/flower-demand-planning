# Безопасность

Демонстрационная поставка FastAPI/Starlette + SQLAlchemy. Реальные персональные данные и промышленная эксплуатация требуют отдельной проверки модели и инфраструктуры.

## 1. Ограничение запросов
- Фиксированное 60-секундное окно: 60 запросов/IP, дополнительная корзина 10 для входа/регистрации и 30 для ресурсоёмких операций. Ответ 429 с Retry-After (секунды), Cache-Control: no-store. Сохранён антибрутфорс по логину.
- IP извлекает Uvicorn из доверенной цепочки X-Forwarded-For; иначе request.client.host. Произвольный заголовок клиента не используется. При известной цепочке выбирается внешний адрес за доверенными прокси.
- По умолчанию счётчики в ограниченной памяти процесса, при FLORAPLAN_RATE_LIMIT_REDIS_URL — общие Redis-счётчики (атомарные INCR+EXPIRE); отказ Redis даёт 503 с Retry-After. Health/static assets исключены. **TODO:** подключить Render Key Value перед масштабированием. Без него — один инстанс; оплачиваемые ресурсы автоматически не создавались.

## 2. Стоимость запросов
- limit, size, page_size 1–100; page 1–1000; offset 0–100000; нарушение → 422 до обращения к БД. Query string до 8 KiB/100 полей; JSON до 2 MiB, multipart до 50 MiB, отдельные загрузки имеют меньший предел.
- PostgreSQL: statement_timeout 30 000 мс, lock_timeout 5 000 мс, connect_timeout/pool_timeout 10 с. Настройка FLORAPLAN_STATEMENT_TIMEOUT_MS. SQLite — локальная разработка. Внешние HTTP-вызовы с timeout.
- Отчёты требуют авторизации; период с двумя датами не больше трёх лет. Справочники и агрегаты/выгрузки не являются обычной пагинированной лентой; экспортные лимиты отдельные. Для длительных фоновых вычислений требуется отдельное измерение.

## 3. Контроль доступа
- Все /api/admin/* требуют admin, включая чтение. Отдельные /api/settings, /api/audit, /api/integration-log работают с необходимыми предметными ролями. /admin в браузере защищён маршрутом; это не замена серверной проверке.
- Сотрудник с назначенным местом хранения получает только эту точку и 403 для чужого заказа, чека, партии и действий по ней. Глобальные предметные роли без назначения работают со всеми точками. Ключ канала продаж изолирован от заказов остальных каналов; чужой статус → 404.

## 4. Секреты и Render
- .env, файлы ключей и выгрузки не коммитятся. Реальные секреты — Render Environment Variables/Secret Files либо локальный неотслеживаемый .env. Production требует секрет подписи ≥32 символов; встроенные demo API keys отключены; первичный пароль администратора ≥12. Не использовать демонстрационные учётные записи в реальной системе.
- Render: FLORAPLAN_ENVIRONMENT=production, FLORAPLAN_SECRET_KEY, FLORAPLAN_ADMIN_PASSWORD, параметры БД и интеграций из render.yaml; UVICORN_TIMEOUT_KEEP_ALIVE=65. Опционально FLORAPLAN_RATE_LIMIT_REDIS_URL, FLORAPLAN_CSP_POLICY, FLORAPLAN_HSTS_ENABLED, FLORAPLAN_STATEMENT_TIMEOUT_MS. Не публиковать значения. Render API key в текущих GitHub Actions не используется; если понадобится — scoped key минимальных полномочий, ротация, GitHub Secrets, без classic-токена.
- GET /api/health возвращает revision (полный SHA из RENDER_GIT_COMMIT), Cache-Control: no-store. Сверять с git rev-parse origin/main; сам push не доказывает обновление сервера.

## 5. Входные данные
- Входные Pydantic-модели запрещают неожиданные поля и NaN/Inf, ограничивают строки, предметные числа, enum и форматы; массивы заказов/позиций ограничены. Логин ≤64, пароль ≤128. Некорректный ввод → 422 без эха исходного тела. ORM использует связанные параметры; динамический отбор таблиц — разрешённые столбцы из метаданных. SQL в миграциях/фикстурах использует только заранее определённые идентификаторы.

## 6. HTTPS, заголовки
- Strict-Transport-Security: max-age=31536000; includeSubDomains только при HTTPS и флаге/production. Локальный HTTP без HSTS. X-Content-Type-Options: nosniff, X-Frame-Options: DENY, Referrer-Policy: same-origin, Permissions-Policy: camera=(), microphone=(), geolocation=().
- CSP по умолчанию: default-src 'self'; img-src 'self' data: https:; script-src 'self'; style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'. Синтаксис CSP требует 'none', не 'deny'. Swagger использует отдельный nonce и разрешённые CDN-ресурсы, SPA без inline-скриптов. Настройка через переменную среды. 500 не содержит traceback. Внешние ошибки платформы могут иметь собственные заголовки.
- Uvicorn --proxy-headers --forwarded-allow-ips ... --timeout-keep-alive 65. В dev доверять loopback. У Render XFP и XFF обрабатываются на доверенной границе; FORWARDED_ALLOW_IPS=* допустим только при гарантированном исключении прямого доступа к ASGI и санитизации цепочки платформой. Если Cloudflare добавляется отдельно — ограничить доверенные CIDR, запретить обход edge, проверить цепочку. Wildcard на открытом порту запрещён. Caddy завершает TLS; внутренний nginx 8081 не опубликован; nginx убирает клиентский XFF на прямом HTTP. Render/Caddy отвечают за HTTP→HTTPS.
- DNS вне кода: SPF — один TXT корневого домена с разрешёнными отправителями по инструкции фактического почтового провайдера; DKIM — TXT/CNAME указанного провайдером selector._domainkey; DMARC — TXT _dmarc, сначала p=none и анализ отчётов, затем карантин/reject после подтверждения SPF/DKIM alignment. Не копировать чужие ключи. DNS не меняли.

## 7. Зависимости и непрерывная проверка
- Точные прямые версии в pyproject.toml; транзитивные версии и SHA256-хеши для Linux CPython 3.12 в requirements-runtime-linux.lock и requirements-dev-linux.lock. Docker устанавливает первый с --require-hashes, GitHub Actions использует второй для тестов. Windows/портативный выпуск использует свои инструкции/версии.
- pip-audit проверяет оба lock-файла на push/PR/еженедельно. Уязвимости дают ненулевой exit code. Нет исключений и continue-on-error.

## 8. Нагрузочный тест
Только изолированный локальный сервер, не публичный Render. В backend/tests_load/locustfile.py сценарий 120 виртуальных пользователей, один IP, авторизация. 429 — штатная защита, отдельно считаются коды, RPS, p99 и 5xx. Тестовые данные не используются для оценки ML. Это проверка защиты, а не промышленной пропускной способности. См. [протокол проверки](docs/SECURITY_VERIFICATION.md).

## 9. Дополнительный аудит
См. [проверку защиты SQL/SSRF/экспорта, логов и конкурентных операций](docs/SECURITY_HARDENING.md), в том числе ограничения действующей инфраструктуры.
