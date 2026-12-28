"""Exact bounded single-supplier order optimization; offline, no database writes."""
from __future__ import annotations

import argparse
import json
import os
import platform
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import median
from time import perf_counter

BPS = 10_000


def _integer(label, value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{label}: expected integer in [{low}, {high}]")
    return value


def _keys(label, data, expected):
    if type(data) is not dict or set(data) != set(expected):
        raise ValueError(f"{label}: expected exactly {', '.join(expected)}")


@dataclass(frozen=True)
class Scenario:
    demand_units: int
    probability_bps: int

    def __post_init__(self):
        _integer("demand_units", self.demand_units, 0, 10**9)
        _integer("probability_bps", self.probability_bps, 1, BPS)


@dataclass(frozen=True)
class SKU:
    sku_id: str
    pack_units: int
    unit_cost_cents: int
    shortage_cost_cents: int
    excess_cost_cents: int
    sellable_days_at_receipt: int
    max_units_before_expiry: int
    scenarios: tuple[Scenario, ...]

    def __post_init__(self):
        if type(self.sku_id) is not str or not self.sku_id.strip() or len(self.sku_id) > 100 or any(ord(ch) < 32 for ch in self.sku_id):
            raise ValueError("sku_id: nonempty identifier of at most 100 characters")
        _integer("pack_units", self.pack_units, 1, 10**9)
        _integer("unit_cost_cents", self.unit_cost_cents, 1, 10**9)
        _integer("shortage_cost_cents", self.shortage_cost_cents, 0, 10**9)
        _integer("excess_cost_cents", self.excess_cost_cents, 0, 10**9)
        if self.shortage_cost_cents == self.excess_cost_cents == 0:
            raise ValueError("at least one loss coefficient must be positive")
        _integer("sellable_days_at_receipt", self.sellable_days_at_receipt, 0, 3650)
        _integer("max_units_before_expiry", self.max_units_before_expiry, 0, 10**9)
        if self.sellable_days_at_receipt == 0 and self.max_units_before_expiry != 0:
            raise ValueError("no order cap allowed with zero sellable days")
        if type(self.scenarios) is not tuple or not 1 <= len(self.scenarios) <= 1000 or not all(isinstance(s, Scenario) for s in self.scenarios):
            raise ValueError("scenarios: tuple of 1-1000 Scenario values")
        if sum(s.probability_bps for s in self.scenarios) != BPS:
            raise ValueError("scenario probabilities must sum to 10000 bps")


@dataclass(frozen=True)
class OrderProblem:
    budget_cents: int
    minimum_order_cents: int
    allow_empty_order: bool
    skus: tuple[SKU, ...]

    def __post_init__(self):
        _integer("budget_cents", self.budget_cents, 0, 10**12)
        _integer("minimum_order_cents", self.minimum_order_cents, 0, 10**12)
        if type(self.allow_empty_order) is not bool:
            raise ValueError("allow_empty_order: expected boolean")
        if type(self.skus) is not tuple or not 1 <= len(self.skus) <= 100 or not all(isinstance(s, SKU) for s in self.skus):
            raise ValueError("skus: tuple of 1-100 SKU values")
        if len({s.sku_id for s in self.skus}) != len(self.skus):
            raise ValueError("duplicate sku_id")

    @classmethod
    def from_dict(cls, data):
        _keys("problem", data, ("budget_cents", "minimum_order_cents", "allow_empty_order", "skus"))
        if type(data["skus"]) is not list or not 1 <= len(data["skus"]) <= 100:
            raise ValueError("skus: expected array of 1-100 items")
        skus = []
        for item in data["skus"]:
            _keys("sku", item, ("sku_id", "pack_units", "unit_cost_cents", "shortage_cost_cents", "excess_cost_cents", "sellable_days_at_receipt", "max_units_before_expiry", "scenarios"))
            raw_scenarios = item["scenarios"]
            if type(raw_scenarios) is not list or not 1 <= len(raw_scenarios) <= 1000:
                raise ValueError("scenarios: expected array of 1-1000 items")
            scenarios = []
            for raw in raw_scenarios:
                _keys("scenario", raw, ("demand_units", "probability_bps"))
                scenarios.append(Scenario(**raw))
            skus.append(SKU(**{**item, "scenarios": tuple(scenarios)}))
        return cls(**{**data, "skus": tuple(skus)})


@dataclass(frozen=True)
class Limits:
    max_states: int = 50_000
    max_transitions: int = 2_000_000
    max_options: int = 50_000
    max_scenario_evaluations: int = 2_000_000

    def __post_init__(self):
        _integer("max_states", self.max_states, 1, 100_000)
        _integer("max_transitions", self.max_transitions, 1, 10_000_000)
        _integer("max_options", self.max_options, 1, 100_000)
        _integer("max_scenario_evaluations", self.max_scenario_evaluations, 1, 10_000_000)


@dataclass(frozen=True)
class Line:
    sku_id: str
    units: int
    packs: int
    spend_cents: int
    loss_cents_bps: int
    max_full_pack_units: int


@dataclass(frozen=True)
class Result:
    status: str
    reason: str
    spend_cents: int | None
    loss_cents_bps: int | None
    lines: tuple[Line, ...]
    peak_states: int
    transitions: int
    options: int

    def to_dict(self):
        return {**asdict(self), "probability_denominator": BPS}


def expected_loss_numerator(sku: SKU, units: int) -> int:
    """Expected newsvendor loss in exact cents * bps (divide by 10000)."""
    return sum(s.probability_bps * (sku.shortage_cost_cents * max(s.demand_units - units, 0)
                                     + sku.excess_cost_cents * max(units - s.demand_units, 0))
               for s in sku.scenarios)


def _option_count(sku, budget):
    return min(sku.max_units_before_expiry // sku.pack_units,
               budget // (sku.pack_units * sku.unit_cost_cents)) + 1


def _prepare(sku, count):
    return tuple((q * sku.unit_cost_cents, expected_loss_numerator(sku, q), q)
                 for q in range(0, count * sku.pack_units, sku.pack_units))


def _failure(status, reason, peak, transitions, options):
    return Result(status, reason, None, None, (), peak, transitions, options)


def optimize(problem: OrderProblem, *, workers: int = 1, limits: Limits = Limits()) -> Result:
    """Sparse multiple-choice knapsack DP. No pruning by spend across MOQ boundary.

    For each exact spend, retain only the lowest loss (deterministic ties by SKU
    quantities). No DB state. A limit hit returns no solution, never 'optimal'.
    """
    if not isinstance(problem, OrderProblem) or not isinstance(limits, Limits):
        raise ValueError("expected validated OrderProblem and Limits")
    _integer("workers", workers, 1, 8)
    skus = sorted(problem.skus, key=lambda x: x.sku_id)
    counts = [_option_count(sku, problem.budget_cents) for sku in skus]
    option_count = sum(counts)
    possible_evaluations = sum(c * len(sku.scenarios) for c, sku in zip(counts, skus))
    if option_count > limits.max_options:
        return _failure("limit_reached", "option limit", 0, 0, option_count)
    if possible_evaluations > limits.max_scenario_evaluations:
        return _failure("limit_reached", "scenario evaluation limit", 0, 0, option_count)
    if workers == 1:
        prepared = [_prepare(sku, count) for sku, count in zip(skus, counts)]
    else:
        with ThreadPoolExecutor(max_workers=min(workers, len(skus))) as executor:
            prepared = list(executor.map(_prepare, skus, counts))

    # spend -> (loss numerator, units tuple), with exact integer arithmetic.
    states = {0: (0, ())}
    transitions = 0
    peak = 1
    for options in prepared:
        following = {}
        for spend, (loss, quantities) in states.items():
            for add_spend, add_loss, units in options:
                transitions += 1
                if transitions > limits.max_transitions:
                    return _failure("limit_reached", "transition limit", peak, transitions - 1, option_count)
                next_spend = spend + add_spend
                if next_spend > problem.budget_cents:
                    break  # options ordered by spend, all costs positive
                candidate = (loss + add_loss, quantities + (units,))
                previous = following.get(next_spend)
                if previous is None and len(following) >= limits.max_states:
                    return _failure("limit_reached", "state limit", max(peak, len(following)), transitions, option_count)
                if previous is None or candidate < previous:
                    following[next_spend] = candidate
        states = following
        peak = max(peak, len(states))

    eligible = ((loss, spend, quantities) for spend, (loss, quantities) in states.items()
                if (spend == 0 and problem.allow_empty_order) or (spend > 0 and spend >= problem.minimum_order_cents))
    best = min(eligible, default=None)
    if best is None:
        return _failure("infeasible", "no full-pack order satisfies budget and MOQ", peak, transitions, option_count)
    loss, spend, quantities = best
    lines = tuple(Line(sku.sku_id, units, units // sku.pack_units, units * sku.unit_cost_cents,
                       expected_loss_numerator(sku, units), sku.max_units_before_expiry // sku.pack_units * sku.pack_units)
                  for sku, units in zip(skus, quantities))
    return Result("optimal", "minimum exact expected loss; empty order" if spend == 0 else "minimum exact expected loss",
                  spend, loss, lines, peak, transitions, option_count)


def benchmark(problem, workers=4, repeats=7, limits=Limits()):
    """Compare end-to-end search with sequential vs bounded parallel option preparation."""
    _integer("workers", workers, 2, 8)
    _integer("repeats", repeats, 3, 20)
    timings = {"sequential": [], "parallel": []}
    first = None
    for repeat in range(repeats):
        order = (("sequential", 1), ("parallel", workers))
        for mode, count in (order if repeat % 2 == 0 else reversed(order)):
            start = perf_counter()
            result = optimize(problem, workers=count, limits=limits)
            timings[mode].append(perf_counter() - start)
            if first is None:
                first = result
            elif first != result:
                raise RuntimeError("parallel and sequential search results differ")
    if first.status != "optimal":
        raise ValueError(f"benchmark did not complete exact optimization: {first.status}")
    medians = {mode: median(samples) for mode, samples in timings.items()}
    return {"scope": "offline software runtime only; not business efficacy",
            "environment": {"python": platform.python_version(), "platform": platform.system(), "logical_cpus": os.cpu_count()},
            "workers": workers,
            "repeats": repeats, "exact_result_equivalence": True, "result": first.to_dict(),
            "seconds": timings, "median_seconds": medians,
            "speedup": medians["sequential"] / medians["parallel"]}


def _strict_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key: {key}")
        obj[key] = value
    return obj


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--out", type=Path, help="write new JSON result; never overwrite")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--max-states", type=int, default=Limits.max_states)
    parser.add_argument("--max-transitions", type=int, default=Limits.max_transitions)
    parser.add_argument("--max-options", type=int, default=Limits.max_options)
    parser.add_argument("--max-scenario-evaluations", type=int, default=Limits.max_scenario_evaluations)
    parser.add_argument("--benchmark-repeats", type=int)
    args = parser.parse_args(argv)
    try:
        if args.input.stat().st_size > 16 * 1024**2:
            raise ValueError("input exceeds 16 MiB")
        problem = OrderProblem.from_dict(json.loads(args.input.read_text(encoding="utf-8"), object_pairs_hook=_strict_object))
        limits = Limits(args.max_states, args.max_transitions, args.max_options, args.max_scenario_evaluations)
        result = (benchmark(problem, args.workers, args.benchmark_repeats, limits) if args.benchmark_repeats is not None
                  else optimize(problem, workers=args.workers, limits=limits).to_dict())
        output = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
        if args.out:
            with args.out.open("x", encoding="utf-8") as file:
                file.write(output)
        else:
            print(output, end="")
        return 0 if args.benchmark_repeats is not None or result["status"] == "optimal" else 2
    except (OSError, ValueError, RuntimeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
