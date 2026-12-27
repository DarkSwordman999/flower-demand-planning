"""Verified four official CSV snapshots -> rolling tuning -> candidate registry (no auto promotion)."""
import argparse,hashlib,json
from pathlib import Path
from .lifecycle import sha256,load_json,valid_version
from .tune_tokyo import run

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for x in ("data","output","registry","hashes"):p.add_argument("--"+x,type=Path,required=True)
    p.add_argument("--version",default="auto");p.add_argument("--previous",type=Path);p.add_argument("--if-changed",action="store_true")
    a=p.parse_args()
    actual={str(y):sha256(a.data/f"{y}.csv") for y in (2023,2024,2025,2026)}
    if a.version=="auto":a.version="tokyo-"+hashlib.sha256(json.dumps(actual,sort_keys=True).encode()).hexdigest()[:16]
    valid_version(a.version)
    if actual!=load_json(a.hashes):raise ValueError("One or more CSV digests do not match approved input manifest")
    if a.if_changed:
        for path in a.registry.glob("*/manifest.json"):
            m=load_json(path)
            if m.get("domain")=="flower-tokyo" and m.get("data_sha256")==actual:
                print("Unchanged approved input; candidate already exists",m["version"]);return
    if (a.registry/a.version).exists() or a.output.exists():raise FileExistsError("Choose new candidate version and output")
    run(a.data,a.output,a.previous,a.registry,a.version)
    print("Candidate registered; review metrics before explicit research promotion. No production change.")
if __name__=="__main__":main()
