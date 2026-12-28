"""Deterministic software fixtures and exhaustive oracle; no business data."""
from dataclasses import replace
from itertools import product
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO

from ml.supplier_optimizer import (Limits, OrderProblem, SKU, Scenario, benchmark,
                                  expected_loss_numerator, main, optimize)


def sku(name, pack=2, cost=100, cap=10, demand=5, shortage=300, excess=100):
    return SKU(name, pack, cost, shortage, excess, 5, cap,
               (Scenario(demand, 7500), Scenario(demand + 2, 2500)))


def brute_force(problem):
    """Independent Cartesian oracle for small technical cases only."""
    skus = sorted(problem.skus, key=lambda x: x.sku_id)
    results = []
    for quantities in product(*(range(0, s.max_units_before_expiry + 1, s.pack_units) for s in skus)):
        spend = sum(s.unit_cost_cents * q for s, q in zip(skus, quantities))
        if spend > problem.budget_cents:
            continue
        if spend == 0 and not problem.allow_empty_order or 0 < spend < problem.minimum_order_cents:
            continue
        loss = sum(scenario.probability_bps * (s.shortage_cost_cents * (scenario.demand_units - q)
                   if q < scenario.demand_units else s.excess_cost_cents * (q - scenario.demand_units))
                   for s, q in zip(skus, quantities) for scenario in s.scenarios)
        results.append((loss, spend, quantities))
    return min(results, default=None)


class SupplierOptimizerTests(unittest.TestCase):
    def test_exact_oracle_32_combinations_and_parallel_equivalence(self):
        for budget, moq, allow_empty in product((0, 250, 500, 1400), (0, 200, 600, 1600), (True, False)):
            problem = OrderProblem(budget, moq, allow_empty,
                       (sku("B", 3, 70, 8, 3), sku("A", 2, 120, 9), sku("C", 1, 200, 4, 1)))
            with self.subTest(budget=budget, moq=moq, allow_empty=allow_empty):
                oracle = brute_force(problem)
                result = optimize(problem)
                self.assertEqual(result, optimize(problem, workers=4))
                if oracle is None:
                    self.assertEqual(result.status, "infeasible")
                    self.assertIsNone(result.spend_cents)
                else:
                    self.assertEqual(result.status, "optimal")
                    self.assertEqual((result.loss_cents_bps, result.spend_cents,
                                      tuple(line.units for line in result.lines)), oracle)

    def test_expiry_rounds_down_and_zero_life_precludes_stock(self):
        problem = OrderProblem(10_000, 0, False, (sku("a", pack=6, cap=11, demand=200),
                            replace(sku("b"), sellable_days_at_receipt=0, max_units_before_expiry=0)))
        result = optimize(problem)
        self.assertEqual([x.units for x in result.lines], [6, 0])
        self.assertEqual([x.max_full_pack_units for x in result.lines], [6, 0])

    def test_joint_budget_prefers_larger_loss_reduction(self):
        a, b = sku("A", pack=5, cap=5, demand=5, shortage=100), sku("B", pack=5, cap=5, demand=5, shortage=900)
        self.assertEqual(optimize(OrderProblem(500, 500, False, (a, b))).lines[1].units, 5)

    def test_moq_is_total_not_per_sku(self):
        a, b = sku("A", pack=4, cap=4, demand=4), sku("B", pack=4, cap=4, demand=4)
        result = optimize(OrderProblem(800, 700, False, (a, b)))
        self.assertEqual(result.status, "optimal")
        self.assertEqual([x.units for x in result.lines], [4, 4])
        self.assertEqual(optimize(OrderProblem(700, 500, False, (a, b))).status, "infeasible")
        empty = optimize(OrderProblem(700, 500, True, (a, b)))
        self.assertEqual(empty.spend_cents, 0)
        self.assertEqual(empty.status, "optimal")

    def test_ties_are_stable_across_input_order(self):
        a, b = sku("A", pack=5, cap=5), sku("B", pack=5, cap=5)
        p = OrderProblem(500, 500, False, (a, b))
        r = optimize(p)
        self.assertEqual(r, optimize(replace(p, skus=(b, a)), workers=2))
        self.assertEqual([x.units for x in r.lines], [0, 5])

    def test_limits_never_label_partial_result_optimal(self):
        p = OrderProblem(2000, 0, True, (sku("A"), sku("B")))
        for limits, reason in ((Limits(max_states=1), "state limit"),
                               (Limits(max_transitions=1), "transition limit"),
                               (Limits(max_options=1), "option limit"),
                               (Limits(max_scenario_evaluations=1), "scenario evaluation limit")):
            result = optimize(p, limits=limits)
            self.assertEqual((result.status, result.reason, result.lines, result.spend_cents),
                             ("limit_reached", reason, (), None))

    def test_validation(self):
        p = OrderProblem(1000, 0, True, (sku("A"),))
        for build in (lambda: replace(p, budget_cents=True),
                      lambda: replace(p, allow_empty_order=1), lambda: replace(p, skus=(sku("A"), sku("A"))),
                      lambda: replace(sku("A"), pack_units=0),
                      lambda: replace(sku("A"), scenarios=(Scenario(3, 9999),)),
                      lambda: replace(sku("A"), sellable_days_at_receipt=0),
                      lambda: replace(sku("A"), max_units_before_expiry=-1),
                      lambda: Scenario(1.0, 10_000), lambda: OrderProblem.from_dict({"budget": 0}),
                      lambda: optimize(p, workers=9)):
            with self.assertRaises(ValueError):
                build()

    def test_weighted_loss_exact_units(self):
        a = SKU("A", 1, 100, 300, 100, 5, 10, (Scenario(4, 2500), Scenario(8, 7500)))
        self.assertEqual(expected_loss_numerator(a, 6), 2500 * 200 + 7500 * 600)

    def test_cli_and_benchmark(self):
        fixture = Path(__file__).parents[2] / "docs" / "fixtures" / "supplier_optimizer_technical.json"
        problem = OrderProblem.from_dict(json.loads(fixture.read_text()))
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "result.json"
            self.assertEqual(main(["--input", str(fixture), "--out", str(out), "--workers", "4"]), 0)
            result = json.loads(out.read_text())
            self.assertEqual(result["status"], "optimal")
            self.assertLessEqual(result["spend_cents"], problem.budget_cents)
            with redirect_stdout(StringIO()) as stream:
                self.assertEqual(main(["--input", str(fixture), "--max-options", "1"]), 2)
            self.assertEqual(json.loads(stream.getvalue())["status"], "limit_reached")
        result = benchmark(OrderProblem(1000, 0, True, (sku("A"), sku("B"))), workers=2, repeats=3)
        self.assertTrue(result["exact_result_equivalence"])
        self.assertEqual(result["result"]["status"], "optimal")


if __name__ == "__main__":
    unittest.main()
