"""Operational unit fixtures are not performance data or training examples."""
import os
import shutil
import json
from pathlib import Path
import pytest
pytest.importorskip("onnxruntime")
from ml import portable_ops as ops
from ml.lifecycle import atomic_json,state

def test_cas_probe_and_no_partial_pointer(tmp_path,monkeypatch):
    root=tmp_path/"registry";old={"active":"v1","previous":None,"schema":["f"],"domain":"credit-bki","revision":4}
    atomic_json(root/"active.json",old)
    def inspect(root,v):return {"version":v,"domain":"credit-bki","schema":["f"]}
    monkeypatch.setattr(ops,"inspect_portable",inspect)
    monkeypatch.setattr(ops,"load_version",lambda root,v,domain:({},inspect(root,v)))
    monkeypatch.setattr(ops,"fingerprint",lambda root:("same",))
    def fail(*args):raise ValueError("bad output")
    monkeypatch.setattr(ops,"probe_candidate",fail)
    with pytest.raises(ValueError,match="revision"):ops.verified_switch(root,"v2","v1",3,{})
    with pytest.raises(ValueError,match="bad output"):ops.verified_switch(root,"v2","v1",4,{})
    assert state(root)==old
    monkeypatch.setattr(ops,"probe_candidate",lambda *a:{"rows":50,"latency_ms":31.0,"status":200})
    with pytest.raises(ValueError,match="latency"):ops.verified_switch(root,"v2","v1",4,{},max_ms=10)
    assert state(root)==old
    s=ops.verified_switch(root,"v2","v1",4,{});assert s["previous"]=="v1" and s["revision"]==5
    assert s["history"][-1]["probe"]["rows"]==50
    def load_invalid_prev(root,v,domain):
        if v=="v2":raise ValueError("tampered")
        return {},inspect(root,v)
    monkeypatch.setattr(ops,"load_version",load_invalid_prev)
    s=ops.verified_switch(root,None,"v2",5,{},rollback=True)
    assert s["active"]=="v1" and s["previous"] is None and s["revision"]==6
    assert len(s["history"])==2

def test_small_or_unlabelled_windows_do_not_claim_quality():
    r=ops.metrics_summary("credit-bki",{"n":100,"prediction_drift":{"probability":{"psi":.9}}})
    assert r["status"]=="insufficient_evidence" and not r["automatic_switch"]
    q={"auc":.72,"pr_auc":.1,"brier":.04,"log_loss":.18,"mean_pd":.07,"observed_default":.03}
    r=ops.metrics_summary("credit-bki",{"n":2000,"observed_events":60,"quality":q,"prediction_drift":{"probability":{"psi":.3}}})
    assert r["status"]=="alert" and set(r["reasons"])=={"prediction_drift","auc_below_research_goal","mean_probability_bias"}
    r=ops.metrics_summary("flower-tokyo",{"n":2000,"series_dates":200,"wape":.4,"bias":.2,"coverage":{"p05":.1,"p50":.5,"p80":.7,"p95":.85}})
    assert r["status"]=="insufficient_evidence"
    assert ops.adjacent("2025-12","2026-01") and not ops.adjacent("2025-12","2026-02")
    with pytest.raises(ValueError):ops.validate_window("../2026-12")

def test_actual_graph_verified_ops(tmp_path):
    source=os.environ.get("PORTABLE_REGISTRY");payload=os.environ.get("PORTABLE_PAYLOAD")
    if not source or not payload:pytest.skip("Private actual graph and canary needed")
    root=tmp_path/"registry";shutil.copytree(source,root);s=state(root)
    req=json.loads(Path(payload).read_text());v=s["active"];previous=s["previous"]
    with pytest.raises(ValueError):ops.verified_switch(root,previous,v,99,req)
    # Both immutable versions already use the same schema; exercise real API before moving pointer.
    changed=ops.verified_switch(root,None,v,int(s.get("revision",0)),req,rollback=True)
    assert changed["active"]==previous and changed["history"][-1]["probe"]["rows"]>0
    restored=ops.verified_switch(root,v,previous,changed["revision"],req)
    assert restored["active"]==v and restored["revision"]==changed["revision"]+1
    monitor=os.environ.get("PORTABLE_OPS_MONITOR");window=os.environ.get("PORTABLE_OPS_WINDOW")
    if monitor and window:
        payload=json.loads(Path(monitor).read_text())
        record=ops.monitor_window(root,window,payload)
        assert record["version"]==v and "evidence" in record
        assert ops.monitor_status(root)["windows"][-1]==record
        with pytest.raises(FileExistsError):ops.monitor_window(root,window,payload)
        assert "records" not in record and "rows" not in record

def test_invalid_registration_never_publishes(tmp_path,monkeypatch):
    from ml import portable
    src=tmp_path/"export";src.mkdir();(src/"bad.onnx").write_bytes(b"not an onnx graph")
    root=tmp_path/"registry"
    meta={"domain":"credit-bki","schema":["f"],"files":{"bad.onnx":{}},
          "selection":"fixture","spec":{"graphs":{"classifier":{"file":"bad.onnx","output":"probability"}},
          "calibration":None,"reference":{},"probability_ref":{}}}
    with pytest.raises(Exception):portable.register_portable(root,"v1",src,meta)
    assert not (root/"v1").exists()
    assert not list(root.glob(".register-*"))
