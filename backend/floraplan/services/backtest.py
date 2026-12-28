"""Offline rolling-origin validation, with explicit observed target rows.

No mutable calendar or weather features are read by the backtest computation.
No missing target is filled with zero, and censored stockout targets are excluded.
"""
from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import func

from .. import appsettings
from ..models import DailySales, StockoutDay, Location
from . import forecasting as fs
from . import tsmodels as tm

QUANTILES = ((0.5, "p50"), (0.8, "p80"), (0.95, "p95"))


def metrics(rows: list[dict]) -> dict:
    a = [r["actual"] for r in rows]
    result = {"n": len(rows), "wape": tm.wape(a, [r["p50"] for r in rows]),
              "bias": tm.bias(a, [r["p50"] for r in rows]),
              "seasonal_naive_wape": tm.wape(a, [r["naive"] for r in rows]), "quantiles": {}}
    result["quantiles"] = quantile_metrics(rows)
    return result


def quantile_metrics(rows: list[dict]) -> dict:
    result = {}
    for q, name in QUANTILES:
        errors = [r["actual"] - r[name] for r in rows]
        result[name] = {
            "nominal": q,
            "coverage": sum(e <= 0 for e in errors) / len(errors) if errors else None,
            "pinball_loss": sum(max(q * e, (q - 1) * e) for e in errors) / len(errors) if errors else None,
        }
    return result

def rolling_origin(db, model, end: date, *, folds: int = 12, horizon: int = 14) -> dict:
    """Evaluate latest non-overlapping folds ending on inclusive historical end.

    Histories use only dated observations before each origin and configured lookback.
    Only explicit DailySales targets on sale locations enter the score.
    """
    if not 1 <= folds <= 15 or not 1 <= horizon <= 60 or end >= date.today():
        raise ValueError("Require 1–15 folds, horizon 1–60, and completed historical end date")
    history = int(appsettings.get(db, "history_days"))
    first = db.query(func.min(DailySales.day)).scalar()
    all_rows = []
    summary = []
    excluded = defaultdict(int)
    by_horizon = defaultdict(list)
    by_group = defaultdict(list)
    for i in range(folds):
        base = end - timedelta(days=(folds-i)*horizon-1)
        stop = base + timedelta(days=horizon)
        if first is None or (base-first).days < 56:
            summary.append({"origin": base.isoformat(), "skip": "less_than_56_days_of_history"})
            continue
        forecasts, _ = fs.compute(db, base, horizon, model, history, backtest=True)
        predictions = {(r["product_id"], r["location_id"], r["day"]): r for r in forecasts}
        data = fs.load(db, base-timedelta(days=history), base-timedelta(days=1), historical=True)
        naive = {key: tm.seasonal_naive(series, horizon) for key, series in data.series.items()}
        locs = [x.id for x in db.query(Location).filter(Location.type.in_(fs.SALE_LOCATIONS))]
        censored = {(p,l,d) for p,l,d in db.query(StockoutDay.product_id,StockoutDay.location_id,StockoutDay.day)
                    .filter(StockoutDay.day>=base, StockoutDay.day<stop, StockoutDay.location_id.in_(locs))}
        observed = {(p,l,d): float(qty) for p,l,d,qty in db.query(DailySales.product_id,DailySales.location_id,DailySales.day,DailySales.qty)
                    .filter(DailySales.day>=base, DailySales.day<stop, DailySales.location_id.in_(locs))}
        rows = []
        excluded["forecast_without_observed_target"] += len(set(predictions)-set(observed))
        for key, actual in observed.items():
            if actual < 0:
                excluded["negative_net_target"] += 1
                continue
            if key in censored:
                excluded["censored_stockout_target"] += 1
                continue
            if key not in predictions:
                excluded["observed_target_without_forecast"] += 1
                continue
            p,l,d = key
            lead = (d-base).days
            row = {**predictions[key], "actual": actual, "naive": float(naive[(p,l)][lead])}
            rows.append(row)
            by_horizon[lead+1].append(row)
            by_group[data.group_of[p]].append(row)
        all_rows.extend(rows)
        summary.append({"origin": base.isoformat(), "end": (stop-timedelta(days=1)).isoformat(), **metrics(rows)})
    return {"protocol": "nonoverlapping_rolling_origin_sales_only", "model_id": model.id,
            "model_version": model.version, "history_days": history, "horizon": horizon,
            "requested_folds": folds, "evaluated_folds": sum(v.get("n", 0)>0 for v in summary),
            "end": end.isoformat(), "metrics": metrics(all_rows),
            "by_horizon": {str(k): metrics(v) for k,v in sorted(by_horizon.items())},
            "by_group": {str(k): metrics(v) for k,v in sorted(by_group.items())},
            "excluded": dict(excluded), "folds": summary,
            "limitations": ["Current archived sales snapshot must be complete and immutable; no historical ingestion revisions.",
                            "Historical sales cohort, current group/store classification and model configuration, not historical versions.",
                            "No mutable weather or holiday coefficients; observed sales are not latent demand.",
                            "No fill-rate or retail savings inference. Pinball loss is in observed quantity units."]}
