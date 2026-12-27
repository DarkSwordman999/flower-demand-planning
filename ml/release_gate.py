"""Explicit release readiness assessment for research models. Never promotes or deploys."""
import argparse,json
from pathlib import Path
from .lifecycle import inspect,state
def evaluate(root,version=None,audit_report=None):
    v=version or state(root).get("active")
    if not v:return {"research_usable":False,"production_eligible":False,"blockers":["no active model"]}
    try:
        # Distinguish the inference-only signed-hash graph contract from legacy trusted joblib.
        from .lifecycle import load_json,valid_version
        header=load_json(Path(root)/valid_version(v)/"manifest.json")
        portable=header.get("format")=="onnx-research-v1"
        if portable:
            from .portable import inspect_portable
            m=inspect_portable(root,v)
        else:m=inspect(root,v)
    except Exception:return {"version":v,"research_usable":False,"production_eligible":False,"blockers":["artifact verification failed"]}
    blockers=list(m.get("limitations",[]))
    if m["domain"].startswith("credit-"):
        auc=m.get("metrics",{}).get("auc")
        if auc is None or auc<.75:blockers.append("AUC < required 0.75 or not evaluated")
        blockers += ["local 90+ DPD/12-month target validation missing","real funded/rejected data and legally reviewed fairness/decision controls missing"]
    elif m["domain"]=="flower-tokyo":
        blockers += ["local retail SKU/store demand and closure/stockout records missing","actual batch, cost, spoilage and procurement policy validation missing"]
    else:blockers.append("unrecognized business domain")
    if audit_report is None:
        blockers.append("fresh dependency vulnerability audit required")
    else:
        try:
            audit=json.loads(Path(audit_report).read_text(encoding="utf-8"))
            if "dependencies" in audit:
                findings=[f"{d['name']}:{v['id']}" for d in audit["dependencies"] for v in d.get("vulns",[])]
                blockers.append("raw audit must be bound to the exact runtime lock and approved time")
            else:
                findings=[f"{v['package']}:{v['id']}" for v in audit["vulnerabilities"]]
                from .lifecycle import sha256
                lock=Path("requirements-portable-linux.lock" if portable else "requirements-service-linux.lock")
                if not lock.exists() or audit.get("lock_sha256")!=sha256(lock):
                    blockers.append("audit report does not match current runtime lock")
            if findings:blockers.append("unresolved dependency advisories: "+", ".join(findings))
        except (OSError,ValueError,KeyError,TypeError):
            blockers.append("dependency audit unavailable or invalid")
    blockers.append("operator-approved production release and real environment acceptance not available")
    # Research registry is intentionally structurally prohibited from production promotion.
    return {"version":v,"domain":m["domain"],"metrics":m["metrics"],"research_usable":True,"production_eligible":False,"blockers":list(dict.fromkeys(blockers))}
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--root",type=Path,required=True);p.add_argument("--version");p.add_argument("--audit-report",type=Path)
    a=p.parse_args();r=evaluate(a.root,a.version,a.audit_report);print(json.dumps(r,ensure_ascii=False,indent=2));raise SystemExit(0 if r["production_eligible"] else 2)
if __name__=="__main__":main()
