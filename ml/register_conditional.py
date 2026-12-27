"""Register a reviewed uncertainty profile beside the frozen ONNX model, never auto-promote."""
import argparse,copy,shutil
from pathlib import Path
from .conditional_calibration import validate_profile
from .portable import inspect_portable,register_portable,state
from .lifecycle import load_json,sha256

def register(source,report,dest,version):
    data=load_json(report);old=data["source_model"]
    m=inspect_portable(source,old)
    if m["domain"]!="flower-tokyo" or state(source)["active"]!=old or sha256(source/old/"manifest.json")!=data["source_manifest_sha256"]:
        raise ValueError("Calibration report does not bind to active source manifest")
    profile=data["profile"];validate_profile(profile)
    if profile["mode"]!=data["selection"]:raise ValueError("Calibration selection mismatch")
    if data["test_candidate"]["mean_pinball_stems"]>=data["test_frozen"]["mean_pinball_stems"]:
        raise ValueError("Candidate did not improve reported pinball loss")
    shutil.copytree(source,dest)
    m=copy.deepcopy(m);m["spec"]["conditional_quantile_profile"]=profile
    m["selection"]="conditional_quantile_candidate";m["calibration_report_sha256"]=sha256(report)
    m["conditional_uncertainty_metrics"]=data["test_candidate"]
    m["limitations"]=[*m["limitations"],"April-Nov 2026 holdout reused; candidate not approved for production or auto-promotion"]
    register_portable(dest,version,source/old,m)
    print("Registered candidate",version,"without promotion; active",state(dest)["active"],flush=True)
def main():
    p=argparse.ArgumentParser(description=__doc__)
    for n in ("source","report","dest"):p.add_argument("--"+n,type=Path,required=True)
    p.add_argument("--version",required=True);a=p.parse_args();register(a.source,a.report,a.dest,a.version)
if __name__=="__main__":main()
