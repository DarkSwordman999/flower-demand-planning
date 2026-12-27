"""Deterministic infrastructure boundary tests; no model training or synthetic performance data."""
import threading
from concurrent.futures import ThreadPoolExecutor
from fastapi import FastAPI,Depends
from fastapi.testclient import TestClient
from pydantic import BaseModel
from ml.runtime import install_runtime,Settings
from ml.release_gate import evaluate
from ml.serving_common import access
KEY="local-research-test-key-123"
AUTH={"X-ML-Key":KEY}
class Shape(BaseModel):
    value:float

def app_for(tmp_path,settings,entered=None,release=None):
    a=FastAPI();install_runtime(a,tmp_path,"example",KEY,settings)
    @a.post("/v1/predict",dependencies=[Depends(access(KEY))])
    def predict(req:Shape):
        if entered:
            entered.set()
            assert release.wait(5)
        return {"ok":True}
    return a

def test_bounds_auth_metrics_and_health(tmp_path):
    cli=TestClient(app_for(tmp_path,Settings(max_body=1024,concurrency=2,requests_per_minute=100)))
    assert cli.get("/health/live").status_code==200
    assert cli.get("/health/ready").status_code==503
    assert cli.get("/metrics").status_code==401
    assert cli.post("/v1/predict",content=b"invalid").status_code==401
    assert cli.post("/v1/predict",headers=AUTH,content=b"invalid").status_code==415
    r=cli.post("/v1/predict",headers={**AUTH,"Content-Type":"application/json"},content=b"x"*1025)
    assert r.status_code==413 and r.headers["cache-control"]=="no-store" and len(r.headers["x-request-id"])==32
    r=cli.post("/v1/predict",headers=AUTH,json={"value":"PRIVATE_INPUT_NOT_FOR_LOG"})
    assert r.status_code==422 and "PRIVATE_INPUT_NOT_FOR_LOG" not in r.text
    r=cli.post("/v1/predict",headers=AUTH,json={"value":2})
    assert r.status_code==200
    m=cli.get("/metrics",headers=AUTH)
    assert m.status_code==200 and "ml_http_requests_total" in m.text and 'status="413"' in m.text
    assert "PRIVATE_INPUT_NOT_FOR_LOG" not in m.text
    assert evaluate(tmp_path)["production_eligible"] is False
def test_rate_and_concurrency_limits(tmp_path):
    cli=TestClient(app_for(tmp_path,Settings(requests_per_minute=1)))
    assert cli.post("/v1/predict",headers=AUTH,json={"value":1}).status_code==200
    assert cli.post("/v1/predict",headers=AUTH,json={"value":1}).status_code==429
    assert cli.get("/health/live").status_code==200
    entered=threading.Event();release=threading.Event()
    a=app_for(tmp_path,Settings(concurrency=1,requests_per_minute=100),entered,release)
    cli=TestClient(a)
    with ThreadPoolExecutor(max_workers=2) as pool:
        future=pool.submit(cli.post,"/v1/predict",headers=AUTH,json={"value":1})
        try:
            assert entered.wait(5)
            r=cli.post("/v1/predict",headers=AUTH,json={"value":1})
            assert r.status_code==429 and r.headers["retry-after"]=="1"
            assert cli.get("/health/live").status_code==200
        finally:release.set()
        assert future.result().status_code==200

def test_secret_file_and_exclusive_key(tmp_path,monkeypatch):
    from ml.runtime import read_key
    monkeypatch.delenv("ML_RESEARCH_KEY",raising=False);monkeypatch.delenv("ML_RESEARCH_KEY_FILE",raising=False)
    import pytest
    with pytest.raises(ValueError):read_key()
    p=tmp_path/"secret";p.write_text(KEY+"\n",encoding="utf-8")
    monkeypatch.setenv("ML_RESEARCH_KEY_FILE",str(p));assert read_key()==KEY
    monkeypatch.setenv("ML_RESEARCH_KEY",KEY)
    with pytest.raises(ValueError):read_key()
