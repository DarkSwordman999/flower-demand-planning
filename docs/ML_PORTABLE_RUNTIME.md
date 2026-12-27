# Изолированный ONNX-инференс и допуск исследовательской версии

## Причина разделения сред

В предыдущей сборке полного Python-стека обнаружены два advisory без зафиксированного исправления: [LightGBM CVE-2026-92786](https://github.com/advisories/GHSA-fhjh-xqqj-cjf5) и [Pillow CVE-2026-137940](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9). Чтобы не снижать качество переобучением на другом алгоритме ради исправления зависимости, доверенные локальные модели экспортируются в ONNX офлайн. Инференс не загружает joblib/pickle. Никаких произвольных загрузок моделей через API.

```text
offline train (доверенная изолированная среда)
 -> export ONNX -> сравнение с исходной моделью на настоящем holdout
 -> SHA-256 всех графов + schema + calibration/reference metadata
 -> immutable ONNX registry -> research-only promote
 -> отдельный CPU ONNX runtime -> local HTTP API /ml
```

В inference-only окружении отсутствуют LightGBM, CatBoost, Pillow (PIL), joblib, sklearn и тренировочные конверторы. Проверено импортами и в чистом venv. ONNX Runtime 1.32.0, numpy 2.3.5, pandas 2.2.3, FastAPI 0.141.1. Полный Linux amd64 CPython 3.12 lock из 25 колёс (`requirements-portable-linux.lock`) с контрольными суммами. Установка `--require-hashes` и pip check прошли. pip-audit 27.12.2026: **известных уязвимостей в этом зафиксированном наборе не найдено**. Это факт проверки на конкретную дату, не гарантия абсолютной безопасности. [SBOM](results/portable_sbom.json), [аудит](results/portable_dependency_audit.json). Обучающая среда по-прежнему содержит отмеченные advisory; её прежний CI-audit остаётся блокирующим, без исключений. Не устанавливать requirements-export или requirements-service в inference-контейнер.

## Реестр графов и API

`ml.portable`: отдельный format=onnx-research-v1; допустимые имена файлов, SHA-256 и размер каждого графа, точная версия runtime и схема входов; активный и совместимый предыдущий граф. CPUExecutionProvider, ограничение числа потоков, размер графов, загрузка только проверенных bytes. Телеметрия ONNX Runtime отключается. JSON manifest содержит агрегированную калибровку/референсы; `/v1/model` не отдаёт полную spec. Нет десериализации pickle. При повреждении — совместимый предыдущий либо отказ и прежняя классическая система. Содержимое локального реестра должно быть доверенным и read-only для сервиса, SHA без внешней подписи не защищает от владельца, способного подменить и файл, и manifest. Никакого production promote.

На отдельном хостовом Linux venv:
```bash
python -m venv .venv-onnx
. .venv-onnx/bin/activate
pip install --require-hashes --only-binary=:all: -r requirements-portable-linux.lock
pip check
```

Выберите утверждённый локальный portable registry из архива, укажите ML_REGISTRY, ML_RESEARCH_KEY_FILE (файл секрета вне Git), запустите `uvicorn ml.portable_serve:app --factory --host 127.0.0.1 --port PORT --workers 1 --no-access-log --no-proxy-headers`. Main остаётся в собственном venv; из предыдущей реализации `ml.proxy_overlay:app` и ML_UPSTREAM направить на локальный порт ONNX. /ml/ (research UI), /api/ml/v1/predict, /api/ml/v1/model, /api/ml/v1/monitor, /api/ml/health/ready, /api/ml/metrics. Отличий в API для пользователя почти нет; модели имеют новую версию. Требуются прежние guard/auth, ограничения нагрузки, секрет, неизменяемость реестра. Доверенный сервис только loopback, не публиковать в интернет.

Контейнер `deploy-ml/Dockerfile.portable` использует тот же официальный закреплённый base image, непривилегированного пользователя, только нужные файлы inference, без training libs, модельного joblib и исходных наборов. `deploy-ml/compose-portable.yaml`: loopback, read-only registry/rootfs, no-new-privileges, секрет-файл, лимиты. Запуск после установки путей ML_REGISTRY_HOST и ML_SECRET_FILE в приватном env-файле:
```bash
docker compose --env-file deploy-ml/.env -f deploy-ml/compose-portable.yaml config
docker compose --env-file deploy-ml/.env -f deploy-ml/compose-portable.yaml build
docker compose --env-file deploy-ml/.env -f deploy-ml/compose-portable.yaml up -d
```

Отдельный CI `.github/workflows/portable-ci.yml`: хешированный lock, проверка импорта без пяти training packages, runtime/portable tests, pip-audit без исключений, сборка контейнера (без публикации образа). Real-data parity и HTTP-тесты проведены в локальном чистом venv на авторизованных публичных наборах; сырые данные и модели в CI не передаются. Старый training CI не удалён, его audit должен продолжать блокировать старое небезопасное окружение. В момент создания нового workflow Docker-движка в исследовательской среде нет; запуск проверен реальным Uvicorn в том же хешированном наборе зависимостей.

Проверка/откат на хосте:
```bash
python -m ml.portable --root artifacts/<portable-registry> status
python -m ml.portable --root artifacts/<portable-registry> rollback
python -m ml.portable --root artifacts/<portable-registry> promote --version <version> --research
python -m ml.release_gate --root artifacts/<portable-registry> --audit-report docs/results/portable_dependency_audit.json
```
Для research моделей gate всё ещё возвращает код 2: бизнес-валидация, target, acceptance и данные обязательны. Аудит portable lock не добавляет прежних двух advisory в список блокеров. Допуск в действующее бизнес-приложение не дан.

## Полная проверка паритета на реальных продажах Токио

Тот же новый независимый набор 04–11.2026: **28 274** прогнозных строки (2 081 уникальный товаро-день). Экспортированы три CatBoost графа точечного ансамбля и четыре LightGBM графа квантилей, в ONNX сохранены веса, порядок квантилей и калибровочные сдвиги. Проверены все строки, а не малая выборка.

| Метрика | Исходный ensemble | ONNX |
|---|---:|---:|
| WAPE | 0,1447745808 | 0,1447745778 |
| MAE, стебли | 4068,256832 | 4068,256749 |
| P95 coverage | 0,9617316262 | 0,9617316262 |

Максимальная абсолютная разница нормализованного точечного прогноза 1,15e-6 (0,0775 стебля в исходных единицах), квантилей 3,44e-6. Для совместимого резервного CatBoost depth5 0,1084 стебля max. Все заданные критерии parity (нормализованное значение 1e-4, WAPE разница 1e-5) выполнены. [Активный ансамбль](results/tokyo-onnx-v1.json), [резерв](results/tokyo-cat5-onnx-v1.json). Это прежние обученные модели без потери качества, не новая обучающая выборка и не реальная розничная оценка. Объяснение — групповые baseline-substitution Shapley-вклады на ONNX-предсказании, не причинность.

Экспорт в офлайн-training venv:
```bash
python -m pip install -r requirements-export.txt
python -m ml.export_portable --artifact artifacts/tokyo-tuned/model.joblib --data data/tokyo --root artifacts/registry-onnx-tokyo --output artifacts/onnx-parity
```
Serving registry: artifacts/registry-onnx-tokyo, активный tokyo-onnx-v1, previous tokyo-cat5-onnx-v1, PORT 8012. [HTTP smoke](results/portable_loadtest.json) на реальной истории (20×14 строк прогнозов), 12/12 успешных запросов при concurrency=2, p95 289 мс, lock-окружение, проверка ключа, объяснения и метрик. Короткий тест в условиях параллельного ML-исследования, не SLA. Чистый inference-runtime: 5 passed; полный исследовательский комплект 24 passed, 1 skipped (проверка отсутствия training libraries неприменима в training env).

## Реальная розничная выгрузка и допуск FEFO

Открытые [данные USDA по продаже срезанных цветов](https://www.nass.usda.gov/Publications/AgCensus/2022/Online_Resources/Census_of_Horticulture_Specialties/hortic_1_013_013.pdf) агрегированы за год; не подходят для обучения суточного розничного SKU–магазин прогноза или оценки партий FEFO. Локальной подтверждённой 1С-выгрузки в проектах нет.

Подготовлен [пустой шаблон суточного движения](templates/local_retail_schema.csv.example) и [пустой шаблон фактических партий](templates/local_lots_schema.csv.example). Псевдонимы SKU/точки, дата, единица stems, дни работы, факт stockout, остатки на начало/конец, приход, перемещения, продажи, списание, корректировка, фактические закупочная и розничная цена, известные календарные флаги; для партий идентификатор, дата прихода, наблюдаемый срок реализации и количество. JSON provenance: source, provenance_verified_by, synthetic=false, unit=stems, as_of; владелец подтверждает действительное происхождение и доступ.

`python -m ml.local_data --csv /private/actual-daily.csv --metadata /private/source.json --lots /private/actual-lots.csv --output work/local-retail`.

Проверяет уникальность дат, бухгалтерский баланс движения, фактические единицы/цены, запрет будущих дат, сверяет партии и сроки. Закрытые дни и цензурированные stockout-наблюдения исключаются из целевого qty (не заменяются нулём), реальные открытые дни с доступным товаром и нулём продаж остаются нулями. Отдельно агрегируются фактические продажи/списания и число пропусков. Целевая величина при отсутствии товара неизвестна, её нельзя выдумывать. Для доказательства бизнес-эффекта затем нужны фактически измеренный нецензурированный спрос и начальные партии, цены/сроки; FEFO replay из предыдущего этапа не запускался на оптовых данных. Пользовательская локальная модель и бизнес-валидация пока не выполнены, поэтому производственный автоматический заказ закрыт.

### Дополнительная сверка локального учёта

Идентификаторы SKU/магазина/партии читаются строками с ведущими нулями; пустые ключи и пустые выгрузки отклоняются. Для каждого SKU × магазина остаток закрытия предыдущего дня должен совпадать с остатком открытия следующего наблюдаемого календарного дня. При пропуске календарных дней разрыв явно учитывается, а остатки через него не додумываются. Дата фактического прихода партии не может быть позже даты выгрузки; будущая дата истечения срока допустима. Эти проверки не доказывают полноту партийных перемещений и не заменяют реальный FEFO-учёт. Эмпирических метрик по розничным цветам пока нет.
