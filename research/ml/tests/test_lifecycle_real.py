"""Use the actual tuned Tokyo artifact and official 2026 CSV, no invented training data."""
import os
from pathlib import Path
import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from ml.lifecycle import register,promote,rollback,load_json,load_active
from ml.serve import create_app
from ml.predict_tokyo import read_history
KEY="local-research-test-key-123"
HEADERS={"X-ML-Key":KEY}
@pytest.fixture
def real(tmp_path):
    source=os.environ.get("TOKYO_TUNED_MODEL");data=os.environ.get("TOKYO_REAL_DATA")
    if not source or not data:pytest.skip("Set real artifact and official CSV directory")
    src=Path(source);meta=load_json(src.with_name("metadata.json"));root=tmp_path/"registry"
    register(root,"v1",src,meta);promote(root,"v1",research=True)
    a,_,_=load_active(root,"flower-tokyo")
    d=read_history([Path(data)/f"{y}.csv" for y in (2023,2024,2025,2026)])
    d=d.merge(a["selected"][["market","product"]],on=["market","product"],validate="many_to_one")
    origin=pd.Timestamp("2026-11-01")
    hx=d[(d.date<=origin)&(d.date>=origin-pd.Timedelta(days=400))].copy()
    hx.date=hx.date.dt.strftime("%Y-%m-%d")
    req={"origin":str(origin.date()),"history":hx.to_dict("records"),"explain":True}
    return root,src,meta,d,req

def test_registry_fallback(real):
    root,src,meta,*_=real
    with pytest.raises(ValueError):promote(root,"v1")
    register(root,"v2",src,meta);promote(root,"v2",research=True)
    with (root/"v2"/"model.joblib").open("ab") as f:f.write(b"corrupted")
    _,m,f=load_active(root,"flower-tokyo");assert m["version"]=="v1" and f
    assert rollback(root)["active"]=="v1"
def test_api_real_forecast_and_monitor(real):
    root,_,_,d,req=real;cli=TestClient(create_app(root,KEY))
    assert cli.post("/v1/predict",json=req).status_code==401
    r=cli.post("/v1/predict",headers=HEADERS,json=req);assert r.status_code==200,r.text
    res=r.json();assert len(res["rows"])==280 and res["research_only"] and not res["fallback"]
    e=res["explanation"];assert np.isclose(e["base_stems"]+sum(e["contributions_stems"].values()),e["point_stems"],atol=1e-5)
    for r in res["rows"]:assert r["p05_stems"]<=r["p50_stems"]<=r["p80_stems"]<=r["p95_stems"]
    p=pd.DataFrame(res["rows"]);p.target=pd.to_datetime(p.target)
    observed=p.merge(d,left_on=["target","market","product"],right_on=["date","market","product"],validate="one_to_one")
    assert len(observed)>0
    outcomes=[{"market":r.market,"product":r.product,"origin":r.origin,"target":str(r.target.date()),"actual":r.quantity,
               "point":r.ensemble_stems,"p05":r.p05_stems,"p50":r.p50_stems,"p80":r.p80_stems,"p95":r.p95_stems} for r in observed.itertuples()]
    mon=cli.post("/v1/outcomes",headers=HEADERS,json={"version":"v1","records":outcomes})
    assert mon.status_code==200,mon.text
    assert mon.json()["n"]==len(observed)
    drift=cli.post("/v1/monitor",headers=HEADERS,json=req);assert drift.status_code==200,drift.text
    future={**req["history"][0],"date":"2026-12-01"}
    assert cli.post("/v1/predict",headers=HEADERS,json={**req,"history":req["history"]+[future]}).status_code==422
def test_classical_fallback_no_quantile_claim(real):
    root,_,_,_,req=real
    with (root/"v1"/"model.joblib").open("ab") as f:f.write(b"corrupted")
    cli=TestClient(create_app(root,KEY))
    r=cli.post("/v1/predict",headers=HEADERS,json=req)
    assert r.status_code==200,r.text
    assert r.json()["fallback"] and not r.json()["quantiles_available"]
    assert all(x["p95_stems"] is None for x in r.json()["rows"])
def test_main_overlay_real(real,monkeypatch):
    pytest.importorskip("floraplan")
    root,_,_,_,req=real
    monkeypatch.setenv("ML_REGISTRY",str(root));monkeypatch.setenv("ML_RESEARCH_KEY",KEY)
    from ml.overlay import app
    base=app();paths={getattr(r,"path",None) for r in base.routes}
    assert "/api/forecast/run" in base.openapi()["paths"] and "/ml" in paths
    cli=TestClient(base);assert cli.get("/ml/").status_code==200
    r=cli.post("/ml/v1/predict",headers=HEADERS,json={**req,"explain":False})
    assert r.status_code==200,r.text

def test_main_proxy_real_and_unavailable(real):
    pytest.importorskip("floraplan")
    import httpx
    from floraplan.main import create_app as main_app
    from ml.proxy_bridge import mount_proxy
    root,_,_,_,req=real
    transport=httpx.ASGITransport(app=create_app(root,KEY))
    cli=TestClient(mount_proxy(main_app(),"http://127.0.0.1:8011",transport))
    r=cli.post("/api/ml/v1/predict",headers=HEADERS,json={**req,"explain":False})
    assert r.status_code==200,r.text
    def unavailable(req):raise httpx.ConnectError("unavailable")
    cli=TestClient(mount_proxy(main_app(),"http://127.0.0.1:8011",httpx.MockTransport(unavailable)))
    r=cli.post("/api/ml/v1/predict",headers=HEADERS,json={**req,"explain":False})
    assert r.status_code==503 and r.json()["authoritative_system_unchanged"]

def test_real_cache_refresh_and_release_gate(real,monkeypatch):
    from ml import runtime
    from ml.release_gate import evaluate
    root,_,_,_,_=real
    original=runtime.load_active;calls=[]
    def counted(*a,**kw):
        calls.append(True);return original(*a,**kw)
    monkeypatch.setattr(runtime,"load_active",counted)
    cli=TestClient(create_app(root,KEY))
    assert cli.get("/health/ready").status_code==200
    assert cli.get("/health/ready").status_code==200
    assert len(calls)==1 and evaluate(root)["production_eligible"] is False
    with (root/"v1"/"model.joblib").open("ab") as f:f.write(b"tamper-test")
    assert cli.get("/health/ready").status_code==503
    assert cli.get("/health/live").status_code==200
    assert "ml_model_ready 0" in cli.get("/metrics",headers=HEADERS).text

def test_fast_inference_features_match_reference(real):
    from ml.tokyo_benchmark import build,build_origin
    root,_,_,d,_=real
    a,_,_=load_active(root,"flower-tokyo")
    for day in ("2024-06-15","2025-11-15","2026-11-01"):
        origin=pd.Timestamp(day)
        history=d[(d.date<=origin)&(d.date>=origin-pd.Timedelta(days=400))]
        slow,features=build(history,a["selected"],keep_unobserved=True,end_date=origin,only_origin=origin)
        fast,other=build_origin(history,a["selected"],origin)
        assert features==other
        pd.testing.assert_frame_equal(slow[features].reset_index(drop=True),fast[features].reset_index(drop=True),check_dtype=False,rtol=1e-8,atol=1e-8)
