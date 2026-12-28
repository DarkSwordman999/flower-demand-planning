# FloraPlan · документационный поиск и каталог цветов

Отдельный исследовательский инструмент для поиска руководств закупщика, FEFO, правил запасов и интеграций с кассами. Дополнительно — поиск по каталогу реально наблюдавшихся товарных наименований оптового рынка Токио. Возвращает исходный документ/название, не формирует заказ, не меняет цены, остатки и прогнозы. Нет доступа к рабочей БД или клиентским данным. Это основа помощника закупщика с источниками, а не автономная закупка или RAG-генерация.

PostgreSQL 17.12, pgvector 0.8.0, 384-мерные эмбеддинги MiniLM [Apache-2.0](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2), FastEmbed 0.10.0, ONNX Runtime 1.32.0, точный cosine без HNSW, FTS RU+EN, RRF. Корпуса разделены и версионируются хешами; предыдущие версии не удаляются. Вход модели ограничен 128 токенами, для длинных инструкций важно учитывать возможное усечение.

### 1. Инструкции закупщика и эксплуатации

41 фрагмент из семи реальных собственных документов, 20 запросов RU/EN и ещё 10 ранее не использованных формулировок.

| Метод | Pilot Recall@5 | Pilot Recall@10 | Проверка Recall@5 | Проверка Recall@10 |
|---|---:|---:|---:|---:|
| FTS | 57,5% | 70% | 40% | 50% |
| pgvector | 75% | 85% | **70%** | 70% |
| RRF | **87,5%** | **100%** | 50% | **80%** |

Дефолт `hybrid` для широкого извлечения десяти кандидатов выбран по pilot; по отдельной выборке полнота ниже. Для короткого списка из пяти результатов стоит сравнивать `vector`. p95 SQL гибридного поиска pilot 3,16 мс, отдельная выборка 6,85 мс; пакет эмбеддингов 20 запросов 0,161 с. Нельзя считать 100% на pilot универсальной точностью.

[Результаты pilot](benchmark.json) · [проверка](holdout_benchmark.json) · [разметки](queries.json), [holdout](holdout_queries.json).

### 2. Реальный каталог цветов (оптовый рынок)

[Официальный CSV Tokyo Metropolitan Government FY2025](https://www.opendata.metro.tokyo.lg.jp/shijyou/2025/result_quantity_flower.csv), SHA-256 `2ae94957f15feec37abc59a2269360dbb4a137748bf0fcfac99eae69d6704a52`. Из него выделены 69 уникальных наименований срезанных цветов, только реальные записи с единицей «стебель» и типом продажи `相対`. Для распространённых японских наименований указаны вручную сопоставленные русские/английские поисковые синонимы и цвета (не синтетические наблюдения и не розничный ассортимент). Никакие товары и количества не выдуманы.

| Метод | Pilot Recall@5 | Pilot Recall@10 | Проверка Recall@5 | Проверка Recall@10 |
|---|---:|---:|---:|---:|
| FTS | **100%** | **100%** | **100%** | **100%** |
| pgvector | 75% | 80% | 70% | 70% |
| RRF | 95% | **100%** | 90% | **100%** |

20 запросов с известными наименованиями и ещё 10 иных формулировок. Для этого небольшого словаря FTS оказался лучше ML, поэтому по умолчанию используется `fts`, но vector и hybrid доступны. MRR FTS на отдельной выборке 0,845, RRF 0,810; p95 SQL FTS 4,26 мс. Это тест поиска категорий и заранее сопоставленных синонимов, не доказательство точности на реальном ассортименте конкретного магазина.

[Измерения каталога](catalog_benchmark.json) · [отдельная проверка](catalog_holdout_benchmark.json) · [разметки](catalog_queries.json), [holdout](catalog_holdout_queries.json).

## Запуск

```sh
pip install -r research/retrieval/requirements.txt
createdb flora_docs_search
python research/retrieval/search.py --database flora_docs_search --cache-dir .embedding-cache --initialize --benchmark research/retrieval/queries.json --out docs-pilot.json
python research/retrieval/search.py --database flora_docs_search --cache-dir .embedding-cache --benchmark research/retrieval/holdout_queries.json --out docs-holdout.json
python research/retrieval/search.py --database flora_docs_search --cache-dir .embedding-cache --query 'Как избежать продажи зарезервированного товара?'
curl -L 'https://www.opendata.metro.tokyo.lg.jp/shijyou/2025/result_quantity_flower.csv' -o tokyo-2025.csv
createdb flora_catalog_search
python research/retrieval/search.py --database flora_catalog_search --cache-dir .embedding-cache --catalog-csv tokyo-2025.csv --initialize --benchmark research/retrieval/catalog_queries.json --out catalog-pilot.json
python research/retrieval/search.py --database flora_catalog_search --cache-dir .embedding-cache --catalog-csv tokyo-2025.csv --benchmark research/retrieval/catalog_holdout_queries.json --out catalog-holdout.json
python research/retrieval/search.py --database flora_catalog_search --cache-dir .embedding-cache --catalog-csv tokyo-2025.csv --query 'розовые розы' --strategy hybrid --top-k 5
```

Работайте в отдельной БД с установленным расширением pgvector. Вес модели и исходный CSV не публикуются, контрольные суммы и измерения сохранены. Тесты проверяют независимость индексов, размерность, совпадение повторной индексации и реальный PostgreSQL/pgvector без обращения к рабочим данным. Для внедрения в производство потребуются собственная номенклатура, отдельная пользовательская проверка качества и правила доступов.


## Сравнение с pg_trgm и устойчивость к опечаткам

PostgreSQL 17.12, pg_trgm 1.6. Триграммный поиск использует максимум `word_similarity(запрос, текст)` и `similarity(запрос, заголовок)`; на небольшом корпусе точный расчёт без утверждений о производительности GiST. Гибриды RRF объединяют два или три независимых ранжирования. Проверка опечаток — 10 контролируемых вариаций размеченных запросов с сохранённой релевантностью, не журнал реальных пользователей. [Документация pg_trgm](https://www.postgresql.org/docs/17/pgtrgm.html).

| Выборка | FTS | Вектор | Триграммы | FTS+вектор | FTS+trgm | Вектор+trgm | Все три |
|---|---:|---:|---:|---:|---:|---:|---:|
| Инструкции: нормальные 20 | 70.0% | 85.0% | 72.5% | 100.0% | 70.0% | 90.0% | 95.0% |
| Инструкции: отдельные 10 | 50.0% | 70.0% | 50.0% | 80.0% | 60.0% | 90.0% | 90.0% |
| Инструкции: опечатки 10 | 80.0% | 80.0% | 80.0% | 100.0% | 80.0% | 100.0% | 100.0% |
| Каталог: нормальные 20 | 100.0% | 80.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| Каталог: отдельные 10 | 100.0% | 70.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| Каталог: опечатки 10 | 50.0% | 40.0% | 100.0% | 50.0% | 100.0% | 100.0% | 100.0% |

Для каталога теперь выбираем `fts_trgm` по умолчанию: сохраняет 100% Recall@10 в трёх малых наборах, поддерживает опечатки и не требует вычисления эмбеддинга запроса. Для инструкций default `all_hybrid`: улучшение полноты отдельного набора с 80% до 90%, но 95% вместо 100% pilot и более высокая задержка, поэтому двусигнальный `hybrid` также сохранён. Выбор основан на этих экспериментах, требуется проверка на реальных пользовательских запросах.

В таблице Recall@10; полные MRR@10, Recall@3/5 и p50/p95 в JSON. Время включает SQL и объединение, но не эмбеддинги. Небольшие выборки и совместная вычислительная нагрузка дают нестабильные абсолютные хвостовые задержки; это диагностика, не SLA. При выборе `fts`, `trigram` и `fts_trgm` модель запроса не загружается. Для большого корпуса нужны план EXPLAIN и отдельное сравнение GiST/GIN, здесь не заявляем ускорение индекса. Все проверки настоящего PostgreSQL с pg_trgm прошли.

- [Инструкции: нормальные 20: исходные Recall, MRR и задержки](trigram_normal.json) · [запросы](queries.json)
- [Инструкции: отдельные 10: исходные Recall, MRR и задержки](trigram_holdout.json) · [запросы](holdout_queries.json)
- [Инструкции: опечатки 10: исходные Recall, MRR и задержки](trigram_typos.json) · [запросы](typo_queries.json)
- [Каталог: нормальные 20: исходные Recall, MRR и задержки](catalog_trigram_normal.json) · [запросы](catalog_queries.json)
- [Каталог: отдельные 10: исходные Recall, MRR и задержки](catalog_trigram_holdout.json) · [запросы](catalog_holdout_queries.json)
- [Каталог: опечатки 10: исходные Recall, MRR и задержки](catalog_trigram_typos.json) · [запросы](catalog_typo_queries.json)

CLI: `--strategy fts`, `vector`, `hybrid`, `trigram`, `fts_trgm`, `vector_trgm`, `all_hybrid`; `--top-k 1..10`. Для существующего экспериментального индекса выполнить `--initialize` для создания расширения pg_trgm (без удаления старых строк).

![Сравнение поиска на запросах с опечатками](trigram-comparison.svg)

Полный backend на изолированном PostgreSQL 17.12: 137 тестов успешно, 1 пропущен. Поисковый модуль: 4 теста успешно, включая настоящее pgvector/pg_trgm. Проверена команда CLI с опечаткой «краснве розы»: первым результатом вернулось реальное название `バラ(赤)`, источник — официальная выгрузка Токио, без загрузки модели для FTS+trigram.
