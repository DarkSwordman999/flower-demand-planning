"""Reproducible forecast kernel benchmark on the real Tokyo wholesale CSV."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import multiprocessing
import os
import platform
import statistics
import threading
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

# Set before numpy/scipy import and inherit in spawned workers.
for key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS'):
    os.environ[key] = '1'
import numpy as np
import psutil
from floraplan.services.forecasting import GroupJob, forecast_group

SOURCE = 'https://www.opendata.metro.tokyo.lg.jp/shijyou/2025/result_quantity_flower.csv'


def load_jobs(path: Path, count: int, observations: int = 120) -> list[GroupJob]:
    groups = defaultdict(lambda: defaultdict(float))
    with path.open(encoding='utf-8-sig', newline='') as f:
        for row in csv.DictReader(f):
            if row['種別'] != '切花' or row['単位'] != '本' or row['販売方法'] != '相対':
                continue
            try:
                quantity = float(row['卸売数量'])
                if not np.isfinite(quantity) or quantity < 0:
                    continue
                groups[(row['花き市場ID'], row['品名'])][row['日付']] += quantity
            except (TypeError, ValueError):
                continue
    selected = [(key, series) for key, series in sorted(groups.items()) if len(series) >= observations and sum(series.values()) > 0][:count]
    if len(selected) != count:
        raise ValueError(f'only {len(selected)} eligible series; requested {count}')
    days = [date(2026, 1, 1) + timedelta(days=i) for i in range(14)]
    jobs = []
    for i, (_, series) in enumerate(selected, 1):
        y = np.array([v for _, v in sorted(series.items())][-observations:], dtype=float)
        jobs.append(GroupJob(np.ones(observations), np.ones(14), np.ones(14), days,
                             {'holdout': 28}, 'auto', [(i, 1, y, np.zeros(observations, dtype=bool))]))
    return jobs


def run(jobs, method, workers):
    owner = psutil.Process()
    stopped = threading.Event()
    peak = 0

    def rss():
        total = 0
        for process in [owner, *owner.children(recursive=True)]:
            try:
                total += process.memory_info().rss
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        return total

    def sample():
        nonlocal peak
        while not stopped.is_set():
            peak = max(peak, rss())
            stopped.wait(.025)

    watcher = threading.Thread(target=sample, daemon=True)
    watcher.start()
    startup = 0.0
    start = time.perf_counter()
    try:
        if method == 'sequential':
            result = list(map(forecast_group, jobs))
        else:
            executor = ThreadPoolExecutor(max_workers=workers) if method == 'threads' else ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context('spawn'))
            with executor as ex:
                if method == 'processes_warm':
                    # Start and warm all workers, then time the actual repeated batch.
                    list(ex.map(forecast_group, jobs[:workers * 2]))
                    startup = time.perf_counter() - start
                    start = time.perf_counter()
                result = list(ex.map(forecast_group, jobs))
                elapsed = time.perf_counter() - start
            if method == 'processes_warm':
                return elapsed, result, peak / 2**20, startup
        return time.perf_counter() - start, result, peak / 2**20, startup
    finally:
        stopped.set()
        watcher.join()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--csv', type=Path, required=True)
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--counts', nargs='+', type=int, default=[25, 100])
    ap.add_argument('--workers', type=int, default=4)
    ap.add_argument('--repeats', type=int, default=3)
    args = ap.parse_args()
    meta = {'source': SOURCE, 'sha256': hashlib.sha256(args.csv.read_bytes()).hexdigest(),
            'observations_per_series': 120, 'horizon': 14, 'workers': args.workers,
            'repeats': args.repeats, 'platform': platform.platform(), 'python': platform.python_version(),
            'logical_cpus': os.cpu_count(), 'numpy': np.__version__, 'psutil': psutil.__version__,
            'rss_method': '25ms sampled parent+child RSS sum, shared pages may be counted multiple times; not PSS', 'scope': 'kernel-only; ordered market trading observations; not a forecast accuracy study', 'measurements': []}
    for count in args.counts:
        jobs = load_jobs(args.csv, count)
        forecast_group(jobs[0])  # warm parent libraries, not workers
        expected = None
        elapsed_by_method = defaultdict(list)
        memory_by_method = defaultdict(list)
        startup_by_method = defaultdict(list)
        methods = ['sequential', 'threads', 'processes', 'processes_warm']
        for repeat in range(args.repeats):
            for method in methods[repeat % len(methods):] + methods[:repeat % len(methods)]:
                elapsed, result, memory, startup = run(jobs, method, args.workers)
                if expected is None:
                    expected = result
                if expected != result:
                    raise RuntimeError(f'forecast result differs: {method}, {count}, repeat {repeat+1}')
                elapsed_by_method[method].append(elapsed)
                memory_by_method[method].append(memory)
                startup_by_method[method].append(startup)
                print(f'{count} / {method} / {repeat+1}: {elapsed:.3f}s', flush=True)
        baseline = statistics.median(elapsed_by_method['sequential'])
        meta['measurements'].append({'series': count, 'forecast_rows': count * 14, 'exact_output_equal': True,
            'modes': {method: {'seconds': times, 'median_s': statistics.median(times),
                               'series_per_second': count / statistics.median(times),
                               'speedup': baseline / statistics.median(times),
                               'peak_rss_mib': memory_by_method[method],
                               'warmup_s': startup_by_method[method]} for method, times in elapsed_by_method.items()}})
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
