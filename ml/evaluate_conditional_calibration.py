"""Validation-only selection of conditional uncertainty calibration on real Tokyo data."""
import argparse
from pathlib import Path
import numpy as np
import pandas as pd
from .conditional_calibration import Q,MODES,fit,apply
from .tokyo_benchmark import load,build,metrics
from .predict_tokyo import read_history
from .tune_tokyo import parts,interval
from .portable import load_active
from .lifecycle import atomic_json,sha256

def raw_forecasts(a,rows):
    cols=a["features"];p=np.maximum(0,np.column_stack([a["quantiles"][q].predict(rows[cols]) for q in Q]))
    return np.sort(p,axis=1)
def evaluate(rows,quantiles):
    y=rows.y.to_numpy();scale=rows.scale.to_numpy();error=y[:,None]-quantiles
    losses=np.maximum(error*np.array(Q),error*(np.array(Q)-1))*scale[:,None]
    return {"n":len(rows),"series_dates":int(rows[["series_id","target"]].drop_duplicates().shape[0]),
            "pinball_stems":dict(zip(map(str,Q),losses.mean(axis=0).tolist())),"mean_pinball_stems":float(losses.mean()),
            "coverage":dict(zip(map(str,Q),(y[:,None]<=quantiles).mean(axis=0).tolist())),
            "mean_p95_minus_p05_stems":float(((quantiles[:,-1]-quantiles[:,0])*scale).mean()),
            "median_wape":metrics(rows,quantiles[:,1])["wape"]}
def paired_blocks(rows,old,new):
    y=rows.y.to_numpy();scale=rows.scale.to_numpy();q=np.asarray(Q)
    loss=lambda p:np.maximum((y[:,None]-p)*q,(y[:,None]-p)*(q-1)).mean(axis=1)*scale
    delta=loss(new)-loss(old)
    groups=rows.target.dt.to_period("W").astype(str)
    frame=pd.DataFrame({"week":groups.to_numpy(),"delta":delta}).groupby("week").delta.agg(["sum","count"])
    rng=np.random.default_rng(42);n=len(frame);samples=[]
    for _ in range(250):
        ix=rng.integers(0,n,size=n)
        z=frame.iloc[ix];samples.append(z["sum"].sum()/z["count"].sum())
    return np.quantile(samples,[.025,.975]).tolist()
def run(data,root,out):
    old,selected,meta=load(data);fresh=read_history([data/"2026.csv"])
    d=pd.concat([old,fresh],ignore_index=True);rows,features=build(d,selected)
    _,_,cal,test=parts(rows)
    a,manifest,_=load_active(root,"flower-tokyo")
    if features!=a["features"] or len(test)!=28274:raise ValueError("Expected known historical benchmark and schema")
    c1=interval(cal,"2025-10-01","2026-02-01");c2=interval(cal,"2026-02-01","2026-04-01")
    raw1=raw_forecasts(a,c1);raw2=raw_forecasts(a,c2);rc=raw_forecasts(a,cal);rt=raw_forecasts(a,test)
    reports={};profiles={}
    for mode in MODES:
        profile=fit(c1,raw1,mode);q=apply(c2,raw2,profile)
        reports[mode]=evaluate(c2,q);profiles[mode]=fit(cal,rc,mode)
        print(mode,reports[mode],flush=True)
    # Choose only by the chronologically later pre-test calibration block.
    winner=min(reports,key=lambda mode:reports[mode]["mean_pinball_stems"])
    baseline=np.sort(np.maximum(0,rt+np.asarray(a["quantile_offsets"])),axis=1)
    candidate=apply(test,rt,profiles[winner])
    horizon_reports={}
    for h in (1,7,14):
        mask=test.horizon.to_numpy()==h
        horizon_reports[str(h)]={"frozen":evaluate(test.loc[mask],baseline[mask]),"candidate":evaluate(test.loc[mask],candidate[mask])}
    report={"selection":winner,"test_status":"April-Nov 2026 previously evaluated; not pristine. No new promotion based on reused test.",
            "data_sha256":{str(k):sha256(data/f"{k}.csv") for k in (2023,2024,2025,2026)},"source_model":manifest["version"],"source_manifest_sha256":sha256(root/manifest["version"]/"manifest.json"),
            "fit_n":len(c1),"validation_n":len(c2),"full_calibration_n":len(cal),"validation":reports,
            "test_frozen":evaluate(test,baseline),"test_candidate":evaluate(test,candidate),"horizons":horizon_reports,
            "paired_week_block_delta_pinball_ci95":paired_blocks(test,baseline,candidate),"profile":profiles[winner]}
    out.mkdir(parents=True,exist_ok=False);atomic_json(out/"conditional_calibration.json",report)
    print("FINAL",winner,report["test_frozen"],report["test_candidate"],report["paired_week_block_delta_pinball_ci95"],flush=True)
def main():
    p=argparse.ArgumentParser(description=__doc__)
    for n in ("data","root","output"):p.add_argument("--"+n,type=Path,required=True)
    a=p.parse_args();run(a.data,a.root,a.output)
if __name__=="__main__":main()
