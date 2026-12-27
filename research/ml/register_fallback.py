"""Register the frozen previous real Tokyo ensemble with its actual original reference window."""
import argparse
from pathlib import Path
import joblib
import pandas as pd
from .tokyo_benchmark import load,build,split
from .tune_tokyo import prediction
from .lifecycle import reference,load_json,atomic_json,register,promote

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for k in ("data","previous","candidate","registry","output"):p.add_argument("--"+k,type=Path,required=True)
    p.add_argument("--baseline-version",required=True);p.add_argument("--candidate-version",required=True)
    a=p.parse_args();d,selected,meta=load(a.data);rows,features=build(d,selected);parts=split(rows)
    old=joblib.load(a.previous)
    if old["features"]!=features:raise ValueError("Frozen schema mismatch")
    old={**old,"reference":reference(parts["train"][features]),"point_reference":reference(pd.DataFrame({"normalized_point":prediction(old,parts["calibration"])}))}
    a.output.mkdir(parents=True,exist_ok=False);joblib.dump(old,a.output/"model.joblib",compress=3)
    m=load_json(a.candidate.with_name("metadata.json"));r=load_json(a.candidate.with_name("metrics.json"))
    m={**m,"selection":"previous_frozen_ensemble","metrics":r["test"]["frozen_previous_ensemble"],
       "data_sha256":{str(y):meta["sources"][i]["sha256"] for i,y in enumerate((2023,2024,2025))},"git_sha":"8b3f7540dc77a448767db0d347ef3a5e5f3f925d"}
    atomic_json(a.output/"metadata.json",m);register(a.registry,a.baseline_version,a.output/"model.joblib",m)
    promote(a.registry,a.baseline_version,research=True);promote(a.registry,a.candidate_version,research=True)
    print("Tuned research version active, prior frozen ensemble available for rollback")
if __name__=="__main__":main()
