import os
from pathlib import Path
import numpy as np
import pandas as pd
import pytest
import joblib
from ml.forecast_benchmark import rows,split,FEATURES
from ml.predict_real import make_future,forecast

@pytest.fixture(scope="module")
def observed():
    p=os.environ.get("REAL_FLOWER_CSV")
    if not p:pytest.skip("Set REAL_FLOWER_CSV for a real-data test")
    return pd.read_csv(p,parse_dates=["date"])
def test_temporal_split(observed):
    parts=split(rows(observed,stride=3))
    assert all(a.date.max()<b.origin.min() for a,b in zip(parts,parts[1:]))
def test_future_sales_never_enter_features(observed):
    cut=observed.date.max()-pd.Timedelta(days=14)
    history=observed[observed.date<=cut].copy()
    f=observed[observed.date>cut]
    calendar=f[["date","holiday","school_holiday"]].drop_duplicates()
    full=rows(observed,stride=1)
    expected=full[full.origin==cut].sort_values(["item","store","date"]).reset_index(drop=True)
    actual=make_future(history,calendar).sort_values(["item","store","date"]).reset_index(drop=True)
    pd.testing.assert_frame_equal(expected[FEATURES],actual[FEATURES],check_dtype=False)
def test_inference_bundle(observed):
    path=os.environ.get("REAL_FLOWER_MODELS")
    if not path:pytest.skip("Set REAL_FLOWER_MODELS to trained benchmark joblib")
    cutoff=observed.date.max()-pd.Timedelta(days=14)
    history=observed[observed.date<=cutoff]
    calendar=observed[observed.date>cutoff][["date","holiday","school_holiday"]].drop_duplicates()
    p=forecast(joblib.load(Path(path)),history,calendar,model="ensemble")
    assert len(p)==14*history.groupby(["item","store"]).ngroups
    assert (p.p95>=p.p80).all() and (p.p80>=p.p50).all() and (p.p50>=0).all()
