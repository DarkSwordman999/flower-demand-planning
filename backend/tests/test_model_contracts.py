"""Model logic contracts, not statistical accuracy claims on fabricated data."""
from datetime import date, timedelta
from itertools import permutations, product
from pathlib import Path
from types import SimpleNamespace
import importlib.util
import os

import numpy as np
import pytest

from floraplan.services import purchasing as pur, tsmodels as tm


def test_period_quantile_monotone_and_finite():
    for daily, sigma in product(([0.0], [1.0, 3.2, 0.0], [100.0]*14), (0., .3, 5.)):
        quant = [tm.period_quantile(daily, sigma, alpha) for alpha in np.linspace(.5,.995,100)]
        assert all(np.isfinite(quant)) and min(quant) >= 0
        assert np.all(np.diff(quant) >= -1e-10)


def test_packing_cap_properties():
    for pack, cap in product((1, 5, 20, 100), (0, .1, 3, 19.9, 20, 55.2, 1000)):
        qs = [pur.shelf_safe_pack(float(raw), cap, pack) for raw in np.linspace(0,1200,51)]
        assert qs == sorted(qs)
        assert all(q % pack == 0 and 0 <= q <= cap + 1e-7 for q in qs)


@pytest.mark.parametrize("raw,cap,pack,expected",[
    (13,14,10,10),(6,100,10,10),(27,19,20,0),(99,100,20,100),(0,100,20,0),
])
def test_golden_safe_pack(raw, cap, pack, expected):
    assert pur.shelf_safe_pack(raw,cap,pack)==expected


def test_quantiles_do_not_cross_for_nonnegative_forecasts():
    p50=np.array([0., .3, 10., 1000.])
    for profile in ({"sigma":.5,"k80":None,"k95":None},
                    {"sigma":.1,"k80":2.,"k95":1.},
                    {"sigma":0.,"k80":-1.,"k95":-1.}):
        p80,p95=tm.quantiles(p50,profile)
        assert np.all(p80>=p50) and np.all(p95>=p80)
        assert np.all(np.isfinite(p95))


def test_golden_sba_and_seasonal_naive():
    # The implementation named croston includes the SBA correction.
    assert tm.croston(np.array([0,5,0,0,5,0],float),3)==pytest.approx([.95*5/2.1]*3)
    assert tm.croston(np.zeros(7),4)==pytest.approx([0]*4)
    assert tm.seasonal_naive(np.tile(np.arange(1,8),2),10)==pytest.approx([1,2,3,4,5,6,7,1,2,3])


def test_fefo_golden_independent_of_input_order():
    d=date(2026,1,1)
    batches=[SimpleNamespace(expiry_date=d,available=4.),
             SimpleNamespace(expiry_date=d+timedelta(days=2),available=5.),
             SimpleNamespace(expiry_date=d-timedelta(days=1),available=50.)]
    for b in permutations(batches):
        assert pur.usable_stock(list(b),{d:3.,d+timedelta(days=1):4.,d+timedelta(days=2):4.},d)==8.


def load_reproducer():
    root=Path(__file__).resolve().parents[2]
    spec=importlib.util.spec_from_file_location("flora_reproducer",root/"tools/reproduce.py")
    assert spec and spec.loader
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_metric_regression_comparator_and_no_dataset_substitute(tmp_path):
    module=load_reproducer()
    expected={"n":710,"wape":.4867,"bias":-.0098,"mae":120.57,"rmse":205.39}
    assert not module.compare_metrics(expected,expected)
    assert module.compare_metrics({**expected,"wape":.49},expected)
    fake=tmp_path/"not-the-dataset.csv"; fake.write_text("date,value\n")
    with pytest.raises(ValueError,match="SHA256"):
        module.reproduce(fake)


@pytest.mark.skipif(not os.environ.get("FLORAPLAN_CASHIER_CSV"), reason="Exact public data file must be supplied explicitly")
def test_real_cashier_metric_regression():
    result=load_reproducer().reproduce(Path(os.environ["FLORAPLAN_CASHIER_CSV"]))
    assert result["verification"]["status"]=="pass", result["verification"]["errors"]
