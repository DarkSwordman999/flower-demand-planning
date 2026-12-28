"""Reproducible profile and native supplier benchmark (technical fixtures only)."""
from __future__ import annotations

import argparse
import cProfile
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import pstats

from .supplier_optimizer import Limits, OrderProblem, benchmark_native, optimize

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "docs/fixtures/supplier_optimizer_technical.json"
SOURCE = ROOT / "ml/native/supplier_dp.cpp"


def profile(problem, limits):
    p = cProfile.Profile()
    result = p.runcall(optimize, problem, limits=limits)
    if result.status != "optimal":
        raise ValueError(f"profiling did not complete: {result.status}")
    stats = pstats.Stats(p)
    # pstats internal times are non-overlapping; omit absolute checkout paths.
    names = {"optimize": 0.0, "dict_get": 0.0, "prepare_options": 0.0}
    for (filename, _, name), (_, _, internal, cumulative, _) in stats.stats.items():
        if filename.endswith("supplier_optimizer.py") and name == "optimize":
            names["optimize"] += internal
        elif name == "<method 'get' of 'dict' objects>":
            names["dict_get"] += internal
        elif filename.endswith("supplier_optimizer.py") and name == "_prepare_problem":
            names["prepare_options"] += cumulative
    return {"total_profiled_seconds": stats.total_tt, "solver_internal_seconds": names["optimize"],
            "dict_get_internal_seconds": names["dict_get"], "prepare_cumulative_seconds": names["prepare_options"],
            "transitions": result.transitions, "peak_states": result.peak_states}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native-bin", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=9)
    parser.add_argument("--compiler-label", default="not recorded")
    args = parser.parse_args(argv)
    if args.out.exists():
        parser.error("output already exists")
    raw = FIXTURE.read_bytes()
    small = OrderProblem.from_dict(json.loads(raw))
    large = replace(small, budget_cents=14000, minimum_order_cents=10000,
                    skus=small.skus + tuple(replace(x, sku_id=x.sku_id + "-B") for x in small.skus))
    output = {"scope": "technical software fixtures only; neither demand data nor business metrics",
              "fixture_sha256": hashlib.sha256(raw).hexdigest(),
              "kernel_source_sha256": hashlib.sha256(SOURCE.read_bytes()).hexdigest(),
              "compiler_label": args.compiler_label,
              "large_fixture": "duplicate 12 technical SKU with -B suffix; budget 14000; MOQ 10000; transition cap 10000000",
              "cases": {}}
    for name, problem, limits in (("12_sku", small, Limits()),
                                  ("24_sku", large, Limits(max_transitions=10_000_000))):
        output["cases"][name] = {"profile": profile(problem, limits),
                                 "benchmark": benchmark_native(problem, args.native_bin, args.repeats, limits)}
    with args.out.open("x", encoding="utf-8") as file:
        json.dump(output, file, indent=2)
        file.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
