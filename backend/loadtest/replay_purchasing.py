"""Walk-forward replay of two replenishment policies on a synthetic FloraPlan SQLite history."""
import argparse
import json
import sqlite3
from collections import deque
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import numpy as np

from floraplan.services import tsmodels
from floraplan.services.purchasing import ceil_to, service_level


def read_history(db_path, product, location):
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if product is None or location is None:
            product, location = db.execute(
                "SELECT product_id, location_id FROM daily_sales GROUP BY 1, 2 ORDER BY count(*) DESC, 1, 2 LIMIT 1"
            ).fetchone()
        rows = db.execute("SELECT day, qty FROM daily_sales WHERE product_id=? AND location_id=? ORDER BY day",
                          (product, location)).fetchall()
    if not rows:
        raise ValueError("No matching sales history")
    first = date.fromisoformat(rows[0][0])
    last = date.fromisoformat(rows[-1][0])
    observed = dict(rows)
    history = np.array([observed.get((first + timedelta(days=i)).isoformat(), 0.0)
                        for i in range((last-first).days + 1)])
    return product, location, first, history


def forecast_targets(history, first_day, alpha):
    for i in range(first_day, len(history)):
        past = history[i-84:i]
        params = {"season": 7}
        algo, actual, predicted = tsmodels.select(past, 14, params, tsmodels.candidates_for(past, "auto"))
        prediction = tsmodels.ALGOS[algo](past, 1, params)
        profile = tsmodels.error_profile(actual, predicted)
        yield tsmodels.period_quantile(prediction.tolist(), profile["sigma"], alpha)


def replay(actual, targets, shelf_life, pack):
    stock = deque()
    ordered = missed = expired = sold = 0.0
    for day, (demand, target) in enumerate(zip(actual, targets, strict=True)):
        while stock and stock[0][0] <= day:
            _, quantity = stock.popleft()
            expired += quantity
        replenishment = ceil_to(max(target - sum(q for _, q in stock), 0), pack)
        if replenishment:
            stock.append((day+shelf_life, replenishment))
            ordered += replenishment
        remaining = demand
        while remaining and stock:
            expiry, quantity = stock.popleft()
            taken = min(remaining, quantity)
            remaining -= taken
            sold += taken
            if quantity > taken:
                stock.appendleft((expiry, quantity-taken))
        missed += remaining
    final = sum(q for _, q in stock)
    assert abs(ordered - sold - expired - final) < 1e-6
    return {"ordered": ordered, "sold": sold, "unmet": missed, "expired": expired, "ending_stock": final}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--product", type=int)
    parser.add_argument("--location", type=int)
    parser.add_argument("--days", type=int, default=84)
    args = parser.parse_args()
    if (args.product is None) != (args.location is None):
        parser.error("--product and --location must be supplied together")
    product, location, first, history = read_history(args.database, args.product, args.location)
    first_day = len(history) - args.days
    if args.days < 1 or first_day < 84:
        parser.error("Replay requires 84 days of warm-up before the requested period")
    target = forecast_targets(history, first_day, service_level(150, 70, 0.1, 0.5, 0.95))
    mean = (float(np.mean(history[i-28:i])) for i in range(first_day, len(history)))
    result = {
        "product": product, "location": location, "days": args.days,
        "start": (first + timedelta(days=first_day)).isoformat(),
        "end": (first + timedelta(days=len(history)-1)).isoformat(),
        "demand": float(sum(history[first_day:])), "shelf_life_days": 5, "pack": 5,
        "rolling_mean": replay(history[first_day:], mean, 5, 5),
        "floraplan_forecast": replay(history[first_day:], target, 5, 5),
    }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
