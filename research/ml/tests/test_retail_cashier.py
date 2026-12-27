"""Optional actual-source checks. No generated training observations."""
import os
from pathlib import Path
import numpy as np
import pandas as pd
import pytest
from ml.retail_cashier_benchmark import load,make_rows,partition,HORIZONS

def test_observed_cashier_calendar_and_forecast_cutoffs():
    source=os.environ.get("RETAIL_CASHIER_CSV")
    if not source:pytest.skip("Set path to original CashierData.csv")
    d=load(Path(source));r=make_rows(d);parts=partition(r)
    assert len(d)==1359 and d.index.is_unique and set(r.horizon)==set(HORIZONS)
    assert (r.target-r.origin).dt.days.eq(r.horizon).all()
    for before,after in zip(("train","validation","calibration"),("validation","calibration","test")):
        assert parts[before].target.max()<parts[after].origin.min()
    for h in HORIZONS:
        rows=r[r.horizon==h]
        origin=pd.DatetimeIndex(rows.origin)
        assert np.array_equal(rows.lag0,d.loc[origin,"CutFlowers"])
        aligned=pd.DatetimeIndex(rows.target)-pd.to_timedelta(int(np.ceil(h/7))*7,unit="D")
        assert (aligned<=origin).all()
        assert np.array_equal(rows.seasonal,d.loc[aligned,"CutFlowers"])
    # Real target-day weather is deliberately absent from the feature contract.
    assert not any(c.startswith(("mean_temp","mean_humid","total_prec","mean_sun")) for c in r)

def test_restricted_model_families():
    from ml.retail_cashier_benchmark import create_models
    assert set(create_models())=={"ridge","hgb","xgb"}
