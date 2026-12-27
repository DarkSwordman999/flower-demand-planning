"""Portable service regression. Real parity/requests are read from private local paths only."""
import os,shutil,importlib.util,json
from pathlib import Path
import pytest
pytest.importorskip("onnxruntime")
from fastapi.testclient import TestClient
from ml.portable import load_active,inspect_portable,state,rollback,promote
from ml.release_gate import evaluate
KEY="local-research-test-key-123"
HEADERS={"X-ML-Key":KEY}
def test_lean_dependencies():
    if os.environ.get("PORTABLE_LEAN_REQUIRED")!="1":pytest.skip("Lean environment only")
    for package in ("lightgbm","catboost","PIL","joblib","sklearn"):
        assert importlib.util.find_spec(package) is None
def test_portable_real(tmp_path,monkeypatch):
    source=os.environ.get("PORTABLE_REGISTRY");payload=os.environ.get("PORTABLE_PAYLOAD")
    if not source or not payload:pytest.skip("Set actual exported graph registry and real payload")
    root=tmp_path/"registry";shutil.copytree(source,root)
    s=state(root);m=inspect_portable(root,s["active"]);domain=m["domain"]
    monkeypatch.setenv("ML_REGISTRY",str(root));monkeypatch.setenv("ML_RESEARCH_KEY",KEY);monkeypatch.delenv("ML_RESEARCH_KEY_FILE",raising=False)
    from ml.portable_serve import app
    request=json.loads(Path(payload).read_text(encoding="utf-8"))
    cli=TestClient(app());assert cli.get("/health/ready").status_code==200
    assert cli.post("/v1/predict",json=request).status_code==401
    r=cli.post("/v1/predict",headers=HEADERS,json={**request,"explain":True})
    assert r.status_code==200,r.text
    result=r.json();assert result["model_version"]==s["active"] and result["research_only"]
    if domain=="credit-bki":
        e=result["explanation"]
        assert abs(e["baseline_probability"]+sum(x["probability_delta"] for x in e["contributions"])+e["other_contribution"]-e["probability"])<1e-8
        assert result["decision"] is None
        raw=os.environ.get("PORTABLE_RAW")
        if raw:
            r=cli.post("/v1/bki/raw",headers=HEADERS,json=json.loads(Path(raw).read_text()))
            assert r.status_code==200,r.text
        monitor=os.environ.get("PORTABLE_MONITOR")
        if monitor:
            r=cli.post("/v1/monitor",headers=HEADERS,json=json.loads(Path(monitor).read_text()))
            assert r.status_code==200,r.text
            assert "auc" in r.json()["quality"]
    else:
        assert len(result["rows"])==280
        assert all(row["p05_stems"]<=row["p50_stems"]<=row["p80_stems"]<=row["p95_stems"] for row in result["rows"])
        outcomes=os.environ.get("PORTABLE_OUTCOMES")
        if outcomes:
            r=cli.post("/v1/outcomes",headers=HEADERS,json=json.loads(Path(outcomes).read_text()))
            assert r.status_code==200,r.text
            assert r.json()["n"]>0 and "pinball_stems" in r.json()
    assert "spec" not in cli.get("/v1/model",headers=HEADERS).json()
    assert not evaluate(root)["production_eligible"]
    with pytest.raises(ValueError):promote(root,s["active"])
    assert rollback(root)["active"]==s["previous"]
    r=cli.post("/v1/predict",headers=HEADERS,json=request);assert r.status_code==200,r.text
    assert r.json()["model_version"]==s["previous"]
    promote(root,s["active"],research=True)
    file=next(iter(m["files"]))
    with (root/s["active"]/file).open("ab") as f:f.write(b"unit-tamper")
    r=cli.post("/v1/predict",headers=HEADERS,json=request);assert r.status_code==200,r.text
    assert r.json()["model_version"]==s["previous"]
