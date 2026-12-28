"""Exercise the actual opt-in pool with independent observed Tokyo market series."""

import argparse
import cProfile
import hashlib
import json
import pstats
import statistics
import time
from pathlib import Path

from floraplan.services.warm_pool import WarmForecastPool
from forecast_parallel import forecast_group, load_jobs


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--csv", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    if a.out.exists():
        raise FileExistsError("Refuse to overwrite results")
    jobs = load_jobs(a.csv, 100)
    forecast_group(jobs[0])
    seq = []
    warm = []
    expected = None
    for _ in range(3):
        t = time.perf_counter()
        r = list(map(forecast_group, jobs))
        seq.append(time.perf_counter() - t)
        if expected is not None and r != expected:
            raise AssertionError("Sequential output differs")
        expected = r
    pool = WarmForecastPool()
    try:
        for _ in range(4):
            t = time.perf_counter()
            r = pool.map(forecast_group, jobs, 4, 60)
            warm.append(time.perf_counter() - t)
            if r != expected:
                raise AssertionError("Warm output differs")
    finally:
        pool.shutdown()
    profiler = cProfile.Profile()
    profiler.enable()
    list(map(forecast_group, jobs))
    profiler.disable()
    stats = pstats.Stats(profiler)
    functions = []
    for (file, line, name), (primitive, calls, to, cumulative, _) in sorted(
        stats.stats.items(), key=lambda x: -x[1][3]
    )[:20]:
        functions.append(
            {
                "file": Path(file).name,
                "line": line,
                "function": name,
                "calls": calls,
                "cumulative_s": cumulative,
            }
        )
    outcome = {
        "source": "https://www.opendata.metro.tokyo.lg.jp/shijyou/2025/result_quantity_flower.csv",
        "csv_sha256": hashlib.sha256(a.csv.read_bytes()).hexdigest(),
        "series": 100,
        "rows": 1400,
        "exact_equal": True,
        "workers": 4,
        "sequential_s": seq,
        "cold_then_warm_s": warm,
        "median_sequential_s": statistics.median(seq),
        "median_reused_s": statistics.median(warm[1:]),
        "warm_speedup": statistics.median(seq) / statistics.median(warm[1:]),
        "profiling_total_s": stats.total_tt,
        "profile_top_functions": functions,
    }
    with a.out.open("x", encoding="utf-8") as f:
        json.dump(outcome, f, indent=2)
    print(
        json.dumps(
            {k: v for k, v in outcome.items() if k != "profile_top_functions"}, indent=2
        )
    )


if __name__ == "__main__":
    main()
