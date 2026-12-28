"""Comparison of main statistical core and frozen ML on identical observed turnover rows.
Run from research with full backend installed and its numerical dependencies.
"""
import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
import numpy as np
import pandas as pd
from floraplan.services.forecasting import forecast_series

HASH = "eeedb99ae728600c8e301f7fb33339d52228f8941681eb39ca01ac115e680600"


def compare(source: Path, frozen: Path) -> dict:
    if hashlib.sha256(source.read_bytes()).hexdigest() != HASH:
        raise ValueError("Unexpected original retail data")
    d = pd.read_csv(source, sep=";", decimal=",", usecols=["Date", "CutFlowers"])
    d.Date = pd.to_datetime(d.Date, format="%Y-%m-%d")
    d = d.sort_values("Date")
    y = d.CutFlowers.to_numpy(float)
    if d.Date.duplicated().any() or not d.Date.diff().dropna().eq(pd.Timedelta(days=1)).all() or not np.isfinite(y).all() or (y < 0).any():
        raise ValueError("Invalid observed cashier series")
    m = json.loads(frozen.read_text(encoding="utf-8"))
    if m["source"]["sha256"] != HASH:
        raise ValueError("Frozen cohort differs")
    actual, preds, base, seasonal_last = [], [], [], []
    selected = Counter()
    target_dates = set()
    for i, origin in enumerate(d.Date):
        if origin <= pd.Timestamp("2019-12-31") or i + 1 >= len(y):
            continue
        history = y[max(0, i - 729):i + 1]
        forecast = forecast_series(history, 14, {"holdout": 28, "trend": False}, "auto")
        selected[forecast["algorithm"]] += 1
        for h in (1, 7, 14):
            if i + h >= len(y):
                continue
            target_dates.add(d.Date.iloc[i + h])
            actual.append(y[i + h])
            preds.append(float(forecast["p50"][h - 1]))
            base.append(float(np.mean(history[-14:])))  # Basic moving average, no future observations.
            seasonal_last.append(float(y[i + h - 7 * int(np.ceil(h / 7))]))
    if len(actual) != m["test"]["selected"]["n"] or len(target_dates) != m["test_unique_days"]:
        raise ValueError("Forecast keys differ")
    actual = np.asarray(actual)
    def metrics(p):
        p = np.asarray(p)
        err = p - actual
        return {"n": len(p), "wape": float(np.abs(err).sum()/actual.sum()),
                "bias": float(err.sum()/actual.sum()), "mae": float(np.abs(err).mean()),
                "rmse": float(np.sqrt(np.mean(err**2)))}
    return {"source_sha256": HASH, "unit": "EUR cashier turnover", "test": {"n": len(actual),
            "unique_target_dates": len(target_dates), "main_statistical": metrics(preds),
            "basic_moving_average": metrics(base), "seasonal_last": metrics(seasonal_last), "frozen_ml": m["test"]["selected"]},
            "main_selected_origins": dict(selected),
            "protocol": "Same source hash, held-out origins after 2019-12-31, horizons 1/7/14, rolling 730-day statistical history; fixed main auto selection uses preceding 28 days; historical ML model frozen before test.",
            "limitations": ["Turnover in EUR, not stems, no actual write-offs or inventory.",
                             "Compared main numerical forecasting core without ERP calendar/weather adjustments; no future target information.",
                             "Point metrics only: main count-based quantiles not valid for EUR.",
                             "Overlapping forecasts; previously used test cohort, not new independent evidence. No automatic promotion."]}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--frozen", type=Path, default=Path("docs/results/retail-cashier-cutflowers.json"))
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    result = compare(a.source, a.frozen)
    a.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2, ensure_ascii=False))
