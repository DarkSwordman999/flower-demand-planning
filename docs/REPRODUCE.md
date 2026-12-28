# Воспроизведение реального кассового сравнения

Протокол привязан к оригинальному [CashierData.csv](https://github.com/grimmlab/HorticulturalSalesPredictions/blob/779cf6ddb75d0b4cba564f54748f3135d1b31aac/Data/CashierData.csv) из commit `779cf6ddb75d0b4cba564f54748f3135d1b31aac` и SHA-256 `eeedb99ae728600c8e301f7fb33339d52228f8941681eb39ca01ac115e680600`. Файл скачивается/предоставляется явно, хранится вне Git; команда не скачивает данные, не заменяет их демоданными, не подключается к ERP/Render и не запускает тяжёлое обучение.

Подготовка Linux, Python 3.12:
```bash
python -m venv .venv
. .venv/bin/activate
pip install --require-hashes -r backend/requirements-runtime-linux.lock
make reproduce DATA=/private/CashierData.csv OUTPUT=/private/reproduced.json
```
Также POSIX: `bash scripts/reproduce.sh --source /private/CashierData.csv`; Windows: `python tools/reproduce.py --source C:\\private\\CashierData.csv`. Выход 0 — сверка успешна; 1 — регрессия, 2 — исходный файл отсутствует/контрольная сумма неверна или окружение неполно.

Три метрики пересчитываются на одинаковых 710 строках: Basic, основное стат. ядро и сезонный last weekday. Сравнение WAPE/bias с абсолютным допуском 0,0005 (0,05 п.п.), MAE 0,15 EUR, RMSE 0,25 EUR; число прогнозов и уникальных целей точно. Допуски учитывают возможные численные различия оптимизации, не являются целевым порогом качества. Выход содержит SHA-256 опубликованных отчётов, кодовых файлов, commit и версии пакетов. Точность frozen ML проверяется **согласованностью записи двух опубликованных отчётов, а не переобучением**. Для ML отдельный [эксперимент](../research/docs/ML_RETAIL_CASHIER_CUTFLOWERS.md).

Опциональный тест регрессии: `FLORAPLAN_CASHIER_CSV=/private/CashierData.csv pytest -q backend/tests/test_model_contracts.py` из корня с установленным backend (или запуск из backend и абсолютным путём). Без файла он явно пропускается, обычный CI не скачивает данные. Property/golden тесты независимо проверяют свойства моделей, FEFO, упаковку и ограничения; они не являются измерением реального товара.

Данные и модели не помещались в DVC/LFS ради формального наличия инструмента; публикуются ссылки, hashes и JSON-метрики, веса остаются приватными/проверяемыми в реестре research. При доступе к артефактам указывать дату, версию данных, seed, конфигурацию, commit и SHA256 файла модели; не загружать неизвестные сериализованные веса. Для новой розничной проверки использовать отдельный snapshot и rolling-origin из [методики](PLANNING_QUALITY.md).

Фактический контроль на оригинальном CSV с совпавшим SHA прошёл: [JSON-протокол](../research/docs/results/cashier-reproduction-check.json), 710 прогнозов и 243 уникальных целевых даты, три пересчитанных метрики в пределах опубликованных допусков. ML ранее заморожен, не переобучался.
