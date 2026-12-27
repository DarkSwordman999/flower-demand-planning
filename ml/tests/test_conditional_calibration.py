"""Contract tests only; fabricated values never used for training or reported metrics."""
import numpy as np
import pandas as pd
import pytest
from ml.conditional_calibration import fit,apply,validate_profile
def test_group_profile_fallback_and_order():
    n=240
    rows=pd.DataFrame({"series_id":[0]*120+[1]*120,"horizon":[1]*n,"y":[2.]*120+[5.]*120})
    raw=np.full((n,4),1.)
    profile=fit(rows,raw,"series_horizon",shrink=0,min_rows=100)
    assert profile["counts"]=={"s0:h0":120,"s1:h0":120}
    forecast=pd.DataFrame({"series_id":[0,1,7],"horizon":[1,1,14]})
    out=apply(forecast,np.ones((3,4)),profile)
    assert np.allclose(out[0],2.) and np.allclose(out[1],5.)
    assert np.allclose(out[2],np.sort(np.maximum(0,1+np.asarray(profile["global"]))))
    assert (np.diff(out,axis=1)>=0).all()
def test_invalid_profile_rejected():
    with pytest.raises(ValueError):
        validate_profile({"mode":"series","global":[0]*4,"offsets":{"bad":[0]*4},"counts":{"bad":100}})

def test_outcome_route_uses_injected_verified_manifest(tmp_path):
    from fastapi.testclient import TestClient
    from ml.serve import create_app
    seen=[]
    def inspect_version(root,version):
        seen.append((root,version))
        if version!='verified':raise ValueError("unverified")
        return {"domain":"flower-tokyo","spec":{"series":[{"market":"m","product":"p"}]}}
    key="some-test-ml-key-123456"
    app=create_app(tmp_path,key,inspector=inspect_version)
    cli=TestClient(app)
    record={"market":"m","product":"p","origin":"2026-01-01","target":"2026-01-02","actual":10.,"point":9.,"p05":2.,"p50":9.,"p80":12.,"p95":14.}
    headers={"X-ML-Key":key}
    r=cli.post("/v1/outcomes",headers=headers,json={"version":"verified","records":[record]})
    assert r.status_code==200,r.text
    assert seen[-1]==(tmp_path,"verified") and r.json()["coverage"]["p95"]==1. and r.json()["pinball_stems"]["p50"]==.5
    assert cli.post("/v1/outcomes",headers=headers,json={"version":"verified","records":[{**record,"product":"other"}]}).status_code==422
    assert cli.post("/v1/outcomes",headers=headers,json={"version":"unverified","records":[record]}).status_code==422
