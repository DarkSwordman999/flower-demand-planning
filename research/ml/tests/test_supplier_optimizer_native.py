"""Optional C++17 parity regressions; only deterministic software fixtures."""
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
from itertools import product
import json
from pathlib import Path
import random
import shutil
import subprocess
import tempfile
import unittest

from ml.supplier_optimizer import (Limits, NativeUnavailable, OrderProblem, SKU,
                                   Scenario, main, optimize, optimize_native)
from ml.tests.test_supplier_optimizer import brute_force, sku


@unittest.skipUnless(shutil.which("g++"), "optional g++ compiler not available")
class NativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.binary = Path(temp.name) / "supplier_dp"
        source = Path(__file__).parents[1] / "native" / "supplier_dp.cpp"
        subprocess.run([shutil.which("g++"), "-std=c++17", "-O3", "-Wall", "-Wextra", "-Wpedantic", "-Werror",
                        str(source), "-o", str(cls.binary)], check=True, timeout=60)

    def assert_parity(self, problem, limits=Limits(), workers=1):
        expected = optimize(problem, workers=workers, limits=limits)
        actual = optimize_native(problem, self.binary, workers=workers, limits=limits)
        self.assertEqual(expected, actual)
        return actual

    def test_exact_oracle_32_combinations(self):
        for budget, moq, allow_empty in product((0, 250, 500, 1400), (0, 200, 600, 1600), (True, False)):
            problem = OrderProblem(budget, moq, allow_empty,
                       (sku("B", 3, 70, 8, 3), sku("A", 2, 120, 9), sku("C", 1, 200, 4, 1)))
            with self.subTest(budget=budget, moq=moq, allow_empty=allow_empty):
                result = self.assert_parity(problem, workers=4)
                reference = brute_force(problem)
                if reference is None:
                    self.assertEqual(result.status, "infeasible")
                else:
                    self.assertEqual((result.loss_cents_bps, result.spend_cents,
                                      tuple(x.units for x in result.lines)), reference)

    def test_varied_software_fixtures_and_ties(self):
        rnd = random.Random(1903)
        for case in range(128):
            skus = tuple(sku(str(i), rnd.randint(1, 4), rnd.randint(1, 12), rnd.randint(0, 8),
                            rnd.randint(0, 10), rnd.randint(1, 10), rnd.randint(1, 10))
                         for i in range(rnd.randint(1, 4)))
            p = OrderProblem(rnd.randrange(0, 100), rnd.randrange(0, 100), bool(rnd.randrange(2)), skus)
            with self.subTest(case=case):
                r = self.assert_parity(p)
                expected = brute_force(p)
                if expected is not None:
                    self.assertEqual((r.loss_cents_bps, r.spend_cents, tuple(x.units for x in r.lines)), expected)
                else:
                    self.assertEqual(r.status, "infeasible")
        tie = OrderProblem(500, 500, False, (sku("B", 5, cap=5), sku("A", 5, cap=5)))
        self.assertEqual([x.units for x in self.assert_parity(tie).lines], [0, 5])

    def test_limits_match_complete_counters(self):
        p = OrderProblem(2000, 0, True, (sku("A"), sku("B"), sku("C")))
        for limits in (Limits(max_states=1), Limits(max_states=6), Limits(max_states=7),
                       Limits(max_transitions=1), Limits(max_transitions=11), Limits(max_transitions=50),
                       Limits(max_options=1), Limits(max_scenario_evaluations=1)):
            r = self.assert_parity(p, limits)
            self.assertEqual(r.status, "limit_reached")
            self.assertEqual(r.lines, ())
        # Include the exact transition boundary on a completed run.
        full = self.assert_parity(p)
        self.assertEqual(self.assert_parity(p, Limits(max_transitions=full.transitions)), full)
        self.assertEqual(self.assert_parity(p, Limits(max_transitions=full.transitions - 1)).status, "limit_reached")

    def test_maximum_loss_above_uint64_and_expiry(self):
        # 100 * 1e22 exact loss, larger than uint64. No eligible packs past expiry.
        skus = tuple(SKU(str(i), 1, 10**9, 10**9, 10**9, 0, 0,
                         (Scenario(10**9, 10_000),)) for i in range(100))
        r = self.assert_parity(OrderProblem(10**12, 0, True, skus))
        self.assertEqual(r.loss_cents_bps, 10**24)
        self.assertEqual(r.spend_cents, 0)
        # Compare different losses much greater than uint64 without truncation.
        a = replace(skus[0], sellable_days_at_receipt=3, max_units_before_expiry=5)
        b = replace(skus[1], shortage_cost_cents=10**9-1, sellable_days_at_receipt=3, max_units_before_expiry=5)
        r2 = self.assert_parity(OrderProblem(5*10**9, 0, True, (a, b)))
        self.assertEqual([x.units for x in r2.lines], [5, 0])

    def test_kernel_rejects_malformed_numeric_protocol(self):
        prefix = "FLORA_SUPPLIER_DP_V1\n100 0 1 10 100 1\n"
        for body in ("1\n0 0 0\nextra", "1\n0 10000000000000000000001 0\n",
                     "2\n0 1 0\n0 0 1\n", "1\n-1 0 0\n", "1\n0 " + "9"*100 + " 0\n"):
            run = subprocess.run([str(self.binary)], input=prefix+body, text=True, capture_output=True, timeout=3)
            self.assertNotEqual(run.returncode, 0)
            self.assertEqual(run.stdout, "")

    def test_cli_fallback_is_visible_and_native_parity(self):
        fixture = Path(__file__).parents[2] / "docs/fixtures/supplier_optimizer_technical.json"
        args = ["--input", str(fixture)]
        with redirect_stdout(StringIO()) as native:
            self.assertEqual(main(args + ["--native-bin", str(self.binary)]), 0)
        with redirect_stdout(StringIO()) as fallback, redirect_stderr(StringIO()) as diagnostic:
            self.assertEqual(main(args + ["--native-bin", str(self.binary.with_suffix('.missing'))]), 0)
        a, b = json.loads(native.getvalue()), json.loads(fallback.getvalue())
        self.assertEqual(a.pop("engine"), "native")
        self.assertEqual(b.pop("engine"), "python_fallback")
        self.assertEqual(a, b)
        self.assertIn("using exact Python solver", diagnostic.getvalue())

    def test_missing_executable_is_not_a_benchmark(self):
        p = OrderProblem(1000, 0, True, (sku("A"),))
        with self.assertRaises(NativeUnavailable):
            optimize_native(p, self.binary.with_suffix(".missing"))


if __name__ == "__main__":
    unittest.main()
