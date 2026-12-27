"""Integration checks using only the actual official CSV and fitted research artifact."""
import os
from pathlib import Path
import joblib
import pandas as pd
import pytest
import numpy as np
from ml.tokyo_benchmark import load,build,split
from ml.predict_tokyo import predict_origin

@pytest.fixture(scope='module')
def real():
    root=os.environ.get('TOKYO_REAL_DATA')
    if not root:pytest.skip('Set TOKYO_REAL_DATA to the official three fiscal-year CSVs')
    return load(Path(root))

def test_observed_targets_and_split(real):
    d,selected,_=real
    assert len(selected)==20
    rows,features=build(d,selected)
    parts=split(rows)
    assert 'y' not in features and 'target' not in features
    assert rows.y.notna().all()
    assert ((rows.target-rows.origin).dt.days==rows.horizon).all()
    for previous,next_ in zip(parts.values(),list(parts.values())[1:]):
        assert previous.target.max()<=next_.origin.min()
    observed=rows.merge(selected[['series_id','market','product']],on='series_id').merge(d,left_on=['target','market','product'],right_on=['date','market','product'],validate='many_to_one')
    assert len(observed)==len(rows)
    assert np.allclose(observed.y*observed.scale,observed.quantity)

def test_feature_future_independence(real):
    d,selected,_=real
    selected=selected.iloc[:2]
    origin=pd.Timestamp('2025-08-15')
    full,features=build(d,selected,keep_unobserved=True)
    past,_=build(d[d.date<=origin],selected,keep_unobserved=True,end_date=origin)
    a=full.loc[full.origin==origin,features].reset_index(drop=True)
    b=past.loc[past.origin==origin,features].reset_index(drop=True)
    pd.testing.assert_frame_equal(a,b)

def test_real_inference(real):
    d,_,_=real
    path=os.environ.get('TOKYO_REAL_MODEL')
    if not path:pytest.skip('Set TOKYO_REAL_MODEL to trusted fitted artifact')
    artifact=joblib.load(path)
    origin=pd.Timestamp('2026-03-31')
    p=predict_origin(artifact,d,origin)
    assert len(p)==14*len(artifact['selected'])
    assert p.groupby(['market','product']).horizon.nunique().eq(14).all()
    assert (p[['ensemble_stems','p05_stems','p50_stems','p80_stems','p95_stems']]>=0).all().all()
    assert (p.p05_stems<=p.p50_stems).all() and (p.p50_stems<=p.p80_stems).all() and (p.p80_stems<=p.p95_stems).all()
    assert p.target.min()==origin+pd.Timedelta(days=1)
