import unittest
import pandas as pd
from ml.wholesale_policy_replay import replay


class PolicyReplayTests(unittest.TestCase):
    def test_expiry_mass_balance_and_shortage(self):
        # Small deterministic software fixture only, not a model training dataset.
        source=pd.DataFrame({"date":pd.to_datetime(["2026-04-01","2026-04-02","2026-04-05"]),
                             "quantity":[20.,60.,120.]})
        result=replay(source,[100.,100.,100.],3,100)
        self.assertEqual(result["ordered"],300)
        self.assertEqual(result["sold"],180)
        self.assertEqual(result["shortage"],20)
        self.assertEqual(result["expired"],120)
        self.assertEqual(result["ending_stock"],0)
        self.assertEqual(result["shortage_days"],1)
        self.assertAlmostEqual(result["fill_rate"],.9)
