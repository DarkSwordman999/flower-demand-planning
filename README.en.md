<div align="center">

# FloraPlan

[Русский](README.md) · **English**

**Status:** portfolio/research and ERP demo, not an approved production retail deployment. [Model Card](MODEL_CARD.md) · [Reproduce real metrics](docs/REPRODUCE.md).

**How many flowers should a shop order before the next delivery?** FloraPlan helps buyers balance stockouts against the cost of unsold flowers. It forecasts demand by product and store, checks which lots will still be saleable and recommends quantities in supplier pack sizes.

[![Release](https://img.shields.io/github/v/release/DarkSwordman999/flower-demand-planning?filter=v*&label=release)](https://github.com/DarkSwordman999/flower-demand-planning/releases/latest)
[![Tests and build](https://github.com/DarkSwordman999/flower-demand-planning/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/DarkSwordman999/flower-demand-planning/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-336791?logo=postgresql&logoColor=white)
![React 18](https://img.shields.io/badge/React-18-087EA4?logo=react&logoColor=white)
[![Noncommercial license](https://img.shields.io/badge/license-noncommercial-orange)](#license)

| **14 days** | **3 models** | **3 quantiles** | **2 years** |
|:---:|:---:|:---:|:---:|
| forecast horizon | selected by error | P50 · P80 · P95 | demo sales history |

[Live demo](https://floraplan-demo.onrender.com/) · [Windows releases](../../releases) · [Run locally](#run-locally) · [User guide](docs/USER_GUIDE.md)

</div>

![Application walkthrough](docs/screenshots/floraplan-demo.gif)

*Real local walkthrough: dashboard, demand forecast, purchase calculation, order draft and expiry control. Demo data only; no order is sent to a supplier. (13.1 s, 1440 × 900)*

[Dashboard](docs/screenshots/latest-dashboard.png) · [Forecast](docs/screenshots/latest-forecast.png) · [Calculation](docs/screenshots/latest-order-calculation.png) · [Draft](docs/screenshots/latest-order-draft.png) · [Expiry](docs/screenshots/latest-expiry.png) · [Reproduce](docs/screenshots/README.md)

![Suggested purchase order with four rose varieties and two expiry warnings](docs/screenshots/order.png)

**Why review an ₽80,560 order?** To meet the supplier’s ₽80,000 minimum, FloraPlan increased the order. The buyer can now see that some 80 cm Freedom and 60 cm Pink Floyd roses may expire before they sell. Select **расчёт** (Calculation) on any line to inspect the numbers before saving a draft.

## From demand to delivery

![Store sales feed the forecast, order calculation and stock rotation](docs/showcase/workflow-en.png)

| How many roses will sell over the next two weeks? | Which lots need attention today? |
| :--- | :--- |
| [![Sales and forecast for 60 cm Freedom roses](docs/screenshots/forecast.png)](docs/screenshots/forecast.png) | [![Buyer dashboard showing expiry and markdown alerts](docs/screenshots/dashboard.png)](docs/screenshots/dashboard.png) |
| Compare past sales with the forecast range for 60 cm Freedom roses across all stores or at one location. | The dashboard flags 33 lots with two days or less remaining and recommends markdowns for 23. |

**Try it locally.** Load the demo data and sign in with `buyer` / `demo`. Under **Прогноз спроса** (Demand forecast), select **Роза Freedom 60 см**. Open **Закупки → Расчёт заказа** (Purchasing → Order calculation), select Ecuador Premium Roses and click **Рассчитать** (Calculate). In this example, 360 roses make up 18 packs of 20.

> The interface and linked manuals are in Russian. The screenshots use local demo data. Forecasts and order totals depend on the date. The hosted demo has separate access settings.

## Managing perishable stock

| Where is the stock? | What should go on sale? |
| :--- | :--- |
| [![Lots by location, quantity and expiry date](docs/screenshots/stock.png)](docs/screenshots/stock.png) | [![Projected unsold quantities and suggested discounts](docs/screenshots/expiry.png)](docs/screenshots/expiry.png) |
| Check quantities by store before replenishing. At checkout, the earliest expiring lots go first (FEFO). | The Central store has 13 Lydia roses expiring today. With about eight expected sales, roughly five roses may go unsold. |

### Comparing two ordering methods

![Unmet demand fell from 41 units with a moving average to 36 with forecast-based ordering](docs/showcase/comparison-en.png)

In an [84-day simulation](docs/RENDER_ROLE_RUN.md), the forecast-based policy ordered five extra units and sold all five. **Unmet demand fell by 12.2%** with no write-offs under either policy. This example covers one synthetic product and store combination and excludes budget and supplier schedule constraints.

## How FloraPlan calculates an order

1. **Estimate demand.** Compare seasonal naïve, Holt–Winters and Croston forecasts on held-out data for each series. Historical errors provide the P50, P80 and P95 estimates. Buyers can adjust for holidays such as March 8.
2. **Choose a service level.** The newsvendor model balances lost margin on a missed sale against the cost of writing off excess stock.
3. **Calculate the quantity.** Subtract saleable stock and inbound orders from the target demand quantile, round up to whole packs and check the budget and supplier minimum.
4. **Approve and receive.** A manager reviews the order. Warehouse staff record incoming lots and expiry dates. The system exchanges sales and reservations with 1C:Retail and an online store.

Analysts can track WAPE, bias, turnover and write-offs alongside ABC/XYZ reports. A new forecast version can go live only if its WAPE is no worse than the current version.

## Test results

Six concurrent role sessions made 68 requests on Render with no unexpected errors. A separate administrator session ran in a browser. A local integration test follows an order from forecast and approval through receiving, transfer and sale across two lots. [Test report](docs/RENDER_ROLE_RUN.md) · [API health](https://floraplan-demo.onrender.com/api/health)

## Run locally

**Windows.** Download `FloraPlan-<version>-windows-x64.zip` from [Releases](../../releases), extract it and start `ФлораПлан.exe`. Choose the demo data option on first launch.

**From source** with Python 3.12 and Node.js 22, starting in the repository root with a virtual environment active:

```sh
cd frontend && npm ci && npm run build
cd ../backend && pip install -e ".[dev]"
floraplan demo
floraplan run
```

Open [the app](http://127.0.0.1:8000/) or [API documentation](http://127.0.0.1:8000/api/docs). The local demo accounts are `director`, `buyer`, `storekeeper`, `florist`, `shop` and `analyst`. They share the password `demo`. The local demo administrator uses `admin` / `admin`.

**Docker Compose** with PostgreSQL, the API, scheduler and nginx:

```sh
cd deploy
cp .env.example .env
# Edit .env to set passwords before starting.
docker compose up -d --build
```

[Administrator guide](docs/ADMIN_GUIDE.md) · [Integrations](docs/INTEGRATION.md) · [Staging tests](docs/STAGING_TESTS.md) · [Release notes](docs/RELEASE_NOTES.md)

## Code and editions

The React and TypeScript client lives in [frontend](frontend/). The [backend](backend/) contains the Python API, business logic and tests. Run `pytest` from `backend` for unit and API tests. The browser tests use Playwright.

- `main` is the full multi-user edition (releases tagged `v*`).
- The [basic releases](../../releases) provide an offline edition for one flower shop with Flask and SQLite (`basic-v*`).
- Concurrent purchase and reservation safety: atomic reservations, no overselling, delivery-date expiry rechecks.
- [Basic source edition](editions/basic/README.md) and [operating modes and comparison](docs/editions-and-ml.md) are now part of the same repository.
- [Parallel forecast benchmark on real wholesale observations (Russian)](docs/PARALLEL_FORECAST.md) · [Opt-in warm pool](docs/WARM_FORECAST_POOL.md).
- [Machine learning research](research/README.md) is integrated in the repository and isolated from the statistical forecasting models in `main`.

See the [design documentation](reports/README.md) for requirements, process models, UML and delivery planning. [Diagrams](diagrams/) are available separately.

## Security and resilience

- [Security policy (Russian)](SECURITY.md) — headers, rate limits, access controls and Render settings.
- [Verification protocol (Russian)](docs/SECURITY_VERIFICATION.md) — diffs, reproducible tests and local load-test results.

## License

[Noncommercial use only](LICENSE). Personal study, education and research are permitted. Commercial use requires an agreement with the author. The software is provided as is, without warranty.

### Operational logging

Structured API and scheduler events, request IDs and privacy-safe route templates: [format and verification (Russian)](docs/LOGGING.md).

### Documentation retrieval

[Isolated PostgreSQL + pgvector: methodology, measured results and limits (Russian)](research/retrieval/README.md).


## Procurement economics and measured planning quality

Each proposed order explains the unit underage cost (lost gross margin), overage cost (purchase cost minus assumed net salvage), bounded target fractile, shelf-life cap, package rounding and pre-budget sensitivity. The Planning Quality report uses recorded sales, discounted units, write-offs, stockout markers, inventory days and observed forecast errors. Quantile Calibration reports empirical coverage and pinball loss only for forecasts completed before their target day and explicitly recorded non-stockout observations. These measures do not establish true lost demand, markdown elasticity or production cost savings. The offline 12 × 14-day rolling-origin backtest is available for a validated historical snapshot, not a live database. See the [methodology and assumptions (Russian)](docs/PLANNING_QUALITY.md).

[Developer guide](docs/DEVELOPMENT.md) · [Contributing](CONTRIBUTING.md) · [Privacy and audit](docs/PRIVACY_RETENTION.md) · [SLO](docs/SLO.md). Automatic suggestions respect a whole-pack forecast shelf-life cap; infeasible supplier minima are flagged, manual exceptions require an explicit reason.
