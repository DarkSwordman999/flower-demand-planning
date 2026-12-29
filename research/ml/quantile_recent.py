"""FreshRetailNet-LT residue 5: independent two-fold rolling calibration experiment.

A fresh cohort after residue 4. Compare direct quantile and point-residual
forecast combinations, select only before the final official window. Calibration
uses known outcomes strictly before the first forecast origin, no online test
labels. No production promotion even if a proxy benchmark is improved.
"""
import argparse,json,platform
from pathlib import Path
import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits

from . import freshretail_benchmark as fr
from .quantile_intermit import (SOURCE_HASH,sha,make_features,noncross,measure,sections,
                               make_profile,apply_profile,QS,HORIZONS)

PROTOCOL={"prefix":"2024-12-31","train_cutoff":"2025-03-31",
          "folds":[(("2025-04-15","2025-04-30"),("2025-05-15","2025-05-21")),
                   (("2025-05-15","2025-05-31"),("2025-06-15","2025-06-21"))],
          "calibration":("2025-05-01","2025-06-29"),"test":("2025-07-14","2025-07-20"),
          "cohort":"hash modulo 10 residue 5, distinct from all prior residues",
          "selection":"mean of maximum calibration gap over two folds, tolerance 2pp; then mean relative pinball"}

def load(source):
    for k,v in SOURCE_HASH.items():
        if sha(source/f"{k}.parquet")!=v:raise ValueError("Source hash mismatch")
    raw,meta=fr.load(source/"train.parquet",source/"eval.parquet",10,5)
    df=pd.DataFrame({"series":raw.store_id.astype(str)+":"+raw.product_id.astype(str),"date":raw.dt,
                     "sales":raw.sale_amount,"known":raw.stock_hour6_22_cnt.eq(0),"stockout":raw.stock_hour6_22_cnt})
    return df,{**meta,"sha256":SOURCE_HASH}

def fit(tr,features):
    args=dict(max_iter=100,max_leaf_nodes=31,learning_rate=.07,l2_regularization=1,random_state=42,early_stopping=False)
    w=tr.scale/tr.scale.mean()
    models=[HistGradientBoostingRegressor(loss="quantile",quantile=float(q),**args).fit(tr[features],tr.y,sample_weight=w) for q in QS]
    point=HistGradientBoostingRegressor(loss="absolute_error",**args).fit(tr[features],tr.y,sample_weight=w)
    return models,point

def raw(r,features,models):
    q,p=models;direct=noncross(np.column_stack([m.predict(r[features]) for m in q]))
    pt=np.repeat(np.maximum(0,p.predict(r[features]))[:,None],3,axis=1)
    return {"direct":direct,"residual":pt,"blend_75":.75*direct+.25*pt,"blend_50":.5*direct+.5*pt}

def calibrated(a,pa,b,pb,mode,days):
    keep=np.ones(len(a),bool) if not days else (a.target>=a.target.max()-pd.Timedelta(days=days-1)).to_numpy()
    profile=make_profile(a.loc[keep],pa[keep],mode)
    return apply_profile(b,pb,mode,profile),profile

def run(source,out):
    d0,meta=load(source);d,feats=make_features(d0,PROTOCOL["prefix"]);del d0
    tr=d[(d.target<=PROTOCOL["train_cutoff"])&(d.origin>=PROTOCOL["prefix"])]
    win=lambda bounds:d[d.target.between(*bounds)]
    print("sample",d.series.nunique(),len(tr),flush=True)
    models=fit(tr,feats)
    candidates=[(n,m,days) for n in ("direct","blend_75","blend_50","residual")
                for m in ("horizon","regime","scaled") for days in (0,7,14)]
    reports={str(k):[] for k in candidates}
    for fitwin,valwin in PROTOCOL["folds"]:
        a,b=win(fitwin),win(valwin)
        assert tr.target.max()<a.origin.min() and a.target.max()<b.origin.min()
        ra,rb=raw(a,feats,models),raw(b,feats,models)
        base=measure(b,calibrated(a,ra["residual"],b,rb["residual"],"horizon",0)[0])["mean_pinball"]
        for n,m,days in candidates:
            p,_=calibrated(a,ra[n],b,rb[n],m,days)
            v=measure(b,p);gap=max(q["calibration_gap"] for q in v["quantiles"].values())
            reports[str((n,m,days))].append({"metrics":v,"gap":gap,"relative_pinball":v["mean_pinball"]/base})
    score=lambda k:(float(np.mean([max(0,f["gap"]-.02) for f in reports[str(k)]])),float(np.mean([f["relative_pinball"] for f in reports[str(k)]])))
    chosen=min(candidates,key=score);print("LOCKED",chosen,score(chosen),flush=True)
    cal=win(PROTOCOL["calibration"]);test=win(PROTOCOL["test"])
    assert cal.target.max()<test.origin.min()
    rc=raw(cal,feats,models);names=list(dict.fromkeys([chosen,("residual","horizon",0),("direct","horizon",0)]))
    profiles={}
    for n,m,days in names:
        keep=np.ones(len(cal),bool) if not days else (cal.target>=cal.target.max()-pd.Timedelta(days=days-1)).to_numpy()
        profiles[str((n,m,days))]=make_profile(cal.loc[keep],rc[n][keep],m)
    out.mkdir(parents=True,exist_ok=False)
    art=out/"model.joblib"
    joblib.dump({"models":models,"features":feats,"selected":chosen,"profiles":profiles,"research_only":True,"production_eligible":False},art,compress=3)
    lock={"selected":chosen,"selection":reports,"artifact_sha256":sha(art)}
    (out/"selection_lock.json").write_text(json.dumps(lock,ensure_ascii=False,allow_nan=False,indent=2))
    rt=raw(test,feats,models)
    pred={str(k):apply_profile(test,rt[k[0]],k[1],profiles[str(k)]) for k in names}
    report={"source":meta,"protocol":PROTOCOL,"selected":chosen,"selection":reports,"sample":{"series":int(d.series.nunique()),"train":len(tr),"cal":len(cal),"test":len(test)},
            "eval":{k:sections(test,p) for k,p in pred.items()},"artifact_sha256":sha(art),"selection_lock_sha256":sha(out/"selection_lock.json"),
            "source_code_sha256":sha(__file__),"feature_code_sha256":sha(Path(__file__).with_name("quantile_intermit.py")),"production_eligible":False}
    restored=joblib.load(art);k=chosen
    again=apply_profile(test,raw(test,restored["features"],restored["models"])[k[0]],k[1],restored["profiles"][str(k)])
    report["roundtrip_max_abs_difference"]=float(np.max(np.abs(again-pred[str(k)])))
    (out/"metrics.json").write_text(json.dumps(report,indent=2,ensure_ascii=False,allow_nan=False)+"\n")
    print("FINAL",chosen,{k:(v["all"]["mean_pinball"],v["all"]["mean_calibration_gap"]) for k,v in report["eval"].items()},flush=True)

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--source",type=Path,required=True);p.add_argument("--output",type=Path,required=True)
    a=p.parse_args()
    with threadpool_limits(limits=3):run(a.source,a.output)
