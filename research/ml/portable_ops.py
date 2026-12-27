"""Offline verified research-registry operations; no automatic production changes."""
import argparse
import json
import math
import re
import secrets
import time
from datetime import datetime,timezone,timedelta
from pathlib import Path
from .lifecycle import atomic_json,load_json,state,valid_version,write_lock
from .portable import load_active,load_version,fingerprint,inspect_portable

WINDOW=re.compile(r"\d{4}-\d{2}(?:-\d{2})?\Z")
def utc():return datetime.now(timezone.utc).isoformat()
def validate_window(value):
    if not WINDOW.fullmatch(value):raise ValueError("Window must be YYYY-MM or YYYY-MM-DD")
    datetime.strptime(value,"%Y-%m-%d" if len(value)==10 else "%Y-%m")
    return value

def pointer(old,m,previous,action,probe):
    """Pointer and bounded audit trail commit together, preserving the old reader contract."""
    revision=int(old.get("revision",0))+1
    e={"revision":revision,"utc":utc(),"action":action,"from":old.get("active"),"to":m["version"],"probe":probe}
    return {"active":m["version"],"previous":previous,"schema":m["schema"],"domain":m["domain"],"revision":revision,
            "history":[*old.get("history",[])[-31:],e]}

def application(root,domain,key,loader,signature):
    from .serve import create_app
    if domain=="credit-bki":return create_app(root,"bki",key,loader=loader,signature=signature)
    if domain=="flower-tokyo":return create_app(root,key,loader=loader,signature=signature,inspector=inspect_portable)
    raise ValueError("Unsupported domain")

def check_prediction(result,version,domain):
    if result.get("model_version")!=version or result.get("research_only") is not True:
        raise ValueError("Canary version or research contract mismatch")
    if result.get("fallback") or result.get("fallback_version"):raise ValueError("Canary fallback is not a successful promotion")
    if domain=="credit-bki":
        p=result.get("source_probability")
        if result.get("decision") is not None or not isinstance(p,list) or not p or not all(isinstance(v,(int,float)) and math.isfinite(v) and 0<=v<=1 for v in p):
            raise ValueError("Invalid credit canary response")
        return len(p)
    rows=result.get("rows")
    if not rows or result.get("quantiles_available") is not True:raise ValueError("Missing forecast quantiles")
    for row in rows:
        try:values=[row[k] for k in ("ensemble_stems","p05_stems","p50_stems","p80_stems","p95_stems")]
        except KeyError as e:raise ValueError("Missing forecast canary output") from e
        if not all(isinstance(v,(float,int)) and math.isfinite(v) and v>=0 for v in values) or values[1:]!=sorted(values[1:]):
            raise ValueError("Invalid forecast canary response")
    return len(rows)

def probe_candidate(root,v,domain,payload,loaded):
    from fastapi.testclient import TestClient
    a,m=loaded
    key=secrets.token_urlsafe(24)
    app=application(Path(root),domain,key,lambda *_:(a,m,False),lambda *_:("canary",v))
    with TestClient(app,raise_server_exceptions=False) as cli:
        start=time.monotonic()
        r=cli.post("/v1/predict",headers={"X-ML-Key":key},json=payload)
        elapsed=round((time.monotonic()-start)*1000,2)
    if r.status_code!=200:raise ValueError(f"Canary failed HTTP {r.status_code}")  # no body/PII
    n=check_prediction(r.json(),v,domain)
    return {"rows":n,"latency_ms":elapsed,"status":200}

def verified_switch(root,to,expected,revision,payload,*,rollback=False,max_ms=5000):
    """CAS + verified API probe before changing a research pointer. No request values persisted."""
    root=Path(root)
    if not math.isfinite(max_ms) or max_ms<=0:raise ValueError("Invalid latency ceiling")
    with write_lock(root):
        old=state(root)
        if old.get("active")!=expected or int(old.get("revision",0))!=revision:
            raise ValueError("Active/version revision changed; re-read state")
        target=old.get("previous") if rollback else to
        if not target or target==old.get("active"):raise ValueError("No distinct target to switch to")
        m=inspect_portable(root,target)
        if old.get("active") and (m["schema"]!=old.get("schema") or m["domain"]!=old.get("domain")):
            raise ValueError("Incompatible model contract")
        domain=m["domain"]
        before=fingerprint(root)
        loaded=load_version(root,target,domain)
        probe=probe_candidate(root,target,domain,payload,loaded)
        if probe["latency_ms"]>max_ms:raise ValueError("Canary latency exceeds ceiling")
        # Confirm candidate and old pointer did not mutate during the probe; trusted single-writer registry.
        if inspect_portable(root,target)!=m or before!=fingerprint(root):raise ValueError("Registry changed during canary")
        previous=old.get("active")
        if previous:
            try:load_version(root,previous,domain)
            except Exception:previous=None  # corrupted version is not a valid recovery target
        s=pointer(old,m,previous,"verified_rollback" if rollback else "verified_promote",probe)
        atomic_json(root/"active.json",s)
        return s

def metrics_summary(domain,result):
    """Bounded aggregate evidence; never store user rows, histories, individual scores or outcomes."""
    if domain=="credit-bki":
        n=int(result["n"]);q=result.get("quality")
        observed=result.get("observed_events")
        drift=result.get("prediction_drift",{}).get("probability",{}).get("psi")
        evidence={"n":n,"events":observed,"prediction_psi":drift,
                "quality":{k:q[k] for k in ("auc","pr_auc","brier","log_loss","mean_pd","observed_default")} if q else None}
        enough=n>=1000 and observed is not None and min(observed,n-observed)>=50 and q is not None
        reasons=[]
        if n>=1000 and drift is not None and drift>=.25:reasons.append("prediction_drift")
        if enough and q["auc"]<.75:reasons.append("auc_below_research_goal")
        if enough and abs(q["mean_pd"]-q["observed_default"])>.03:reasons.append("mean_probability_bias")
    elif domain=="flower-tokyo":
        n=int(result["n"])
        evidence={"n":n,"series_dates":int(result["series_dates"]),"wape":result["wape"],"bias":result["bias"],
                  "coverage":{k:result["coverage"][k] for k in ("p05","p50","p80","p95")}}
        enough=n>=1000 and evidence["series_dates"]>=240
        reasons=[]
        if enough and evidence["coverage"]["p95"]<.90:reasons.append("p95_undercoverage")
        if enough and abs(evidence["bias"])>.10:reasons.append("forecast_bias")
        if enough and evidence["wape"]>.25:reasons.append("wape_above_research_goal")
    else:raise ValueError("Unsupported monitor domain")
    return {"evidence":evidence,"status":"alert" if reasons else "ok" if enough else "insufficient_evidence","reasons":reasons,
        "research_only":True,"automatic_switch":False}

def monitor_window(root,window,payload):
    """Run the actual versioned outcome API then persist a unique immutable aggregate window."""
    from fastapi.testclient import TestClient
    root=Path(root);window=validate_window(window)
    with write_lock(root):
        s=state(root);v=s.get("active");domain=s.get("domain")
        if not v:raise ValueError("No active research model")
        path=root/"monitoring"/valid_version(v)/(window+".json")
        if path.exists():raise FileExistsError("Window already recorded; do not overwrite or double count")
        if any(len(p.stem)!=len(window) for p in path.parent.glob("*.json")):
            raise ValueError("Use one reporting granularity per version")
        a,m,f=load_active(root,domain)
        if f or m["version"]!=v:raise ValueError("Active model degraded; resolve fallback first")
        key=secrets.token_urlsafe(24)
        app=application(root,domain,key,lambda *_:(a,m,False),lambda *_:("monitor",v))
        if domain=="flower-tokyo":
            if payload.get("version")!=v:raise ValueError("Outcomes belong to different version")
            if not all(str(row.get("target","")).startswith(window) for row in payload.get("records",[])):
                raise ValueError("Forecast outcomes are outside reporting window")
        endpoint="/v1/monitor" if domain=="credit-bki" else "/v1/outcomes"
        with TestClient(app,raise_server_exceptions=False) as cli:
            r=cli.post(endpoint,headers={"X-ML-Key":key},json=payload)
        if r.status_code!=200:raise ValueError(f"Monitor HTTP {r.status_code}")
        result=r.json()
        if result.get("model_version")!=v:raise ValueError("Monitor model mismatch")
        rec={"window":window,"version":v,"utc":utc(),"domain":domain,**metrics_summary(domain,result)}
        atomic_json(path,rec)
        return rec

def adjacent(a,b):
    if len(a)!=len(b):return False
    if len(a)==10:return datetime.fromisoformat(b)-datetime.fromisoformat(a)==timedelta(days=1)
    first=datetime.strptime(a,"%Y-%m");second=datetime.strptime(b,"%Y-%m")
    return (second.year-first.year)*12+second.month-first.month==1

def monitor_status(root):
    root=Path(root);s=state(root);v=s.get("active")
    if not v:return {"active":None,"windows":[],"automatic_switch":False}
    rows=[load_json(p) for p in sorted((root/"monitoring"/valid_version(v)).glob("*.json"))[-12:]]
    return {"active":v,"previous":s.get("previous"),"revision":int(s.get("revision",0)),"last_transition":s.get("history",[None])[-1] if s.get("history") else None,"windows":rows,
        "manual_review_required":len(rows)>=2 and adjacent(rows[-2]["window"],rows[-1]["window"]) and all(r["status"]=="alert" for r in rows[-2:]),
        "automatic_switch":False}
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--root",type=Path,required=True)
    s=p.add_subparsers(dest="cmd",required=True)
    for cmd in ("promote","rollback"):
        q=s.add_parser(cmd);q.add_argument("--expected-active",required=True,help="Use NONE for first activation")
        q.add_argument("--expected-revision",required=True,type=int);q.add_argument("--payload",type=Path,required=True);q.add_argument("--max-ms",type=float,default=5000)
        if cmd=="promote":q.add_argument("--version",required=True)
    q=s.add_parser("monitor");q.add_argument("--window",required=True);q.add_argument("--payload",type=Path,required=True)
    s.add_parser("status")
    a=p.parse_args()
    if a.cmd in ("promote","rollback"):
        result=verified_switch(a.root,getattr(a,"version",None),None if a.expected_active=="NONE" else a.expected_active,a.expected_revision,load_json(a.payload),rollback=a.cmd=="rollback",max_ms=a.max_ms)
    elif a.cmd=="monitor":result=monitor_window(a.root,a.window,load_json(a.payload))
    else:result=monitor_status(a.root)
    # Never print the wide feature contract in an operations response.
    if "schema" in result:result={k:v for k,v in result.items() if k!="schema"}
    print(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False))
if __name__=="__main__":main()
