"""FreshRetailNet-LT independent residue-2 experiment (research only).

Predeclared candidates, chronological expanding folds, fixed official eval.
No censored targets are treated as observed latent demand in evaluation.
"""
import argparse, hashlib, json, os, platform, sys, time
from pathlib import Path
import numpy as np
import pandas as pd
import joblib
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits

SOURCE_HASH={"train":"e744c537ed16a8254c50f8456de7c5614866d4d8b6787e3cc3b67be02ea2f1e3",
             "eval":"370ca7f995d2a059744e1659eb681e60db694bec2f80a84252426afdd2b6d626"}
FOLDS=[("2025-03-31","2025-04-15","2025-04-30"),
       ("2025-04-30","2025-05-15","2025-05-31"),
       ("2025-05-17","2025-06-01","2025-06-14")]
FINAL_CUT="2025-05-31"; CAL=("2025-06-15","2025-06-29"); TEST=("2025-07-14","2025-07-20")
NAMES=("seasonal_sales","seasonal_known","hgb_observed_sales","hgb_uncensored","hgb_low_weight_corrected")
QS=(.5,.8,.95)

def sha(path):
    h=hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda:f.read(1024*1024),b""):h.update(chunk)
    return h.hexdigest()

def fit(name,train,feats):
    if name.startswith("seasonal_"): return None
    r=train
    target=r.y.to_numpy().copy()
    weights=r.scale.to_numpy().astype(float)
    if name=="hgb_uncensored":
        r=r[r.target_known]; target=r.y.to_numpy(); weights=r.scale.to_numpy()
    if name=="hgb_low_weight_corrected":
        mask=~r.target_known.to_numpy()
        # A weak estimated lower-bound correction from as-of seasonal signal;
        # never interpreted as an observed target. Only used during model fitting.
        target[mask]=np.maximum(target[mask],r.seasonal_known.to_numpy()[mask])
        weights[mask]*=.25
    weights=weights/np.mean(weights)
    m=HistGradientBoostingRegressor(loss="absolute_error",max_iter=100,max_leaf_nodes=31,
        learning_rate=.075,l2_regularization=1,random_state=42,early_stopping=False)
    m.fit(r[feats],target,sample_weight=weights)
    return m

def predict(name,m,r,feats):
    return np.maximum(0,r[name].to_numpy() if m is None else m.predict(r[feats]))

def point_metrics(r,p):
    y=r.y.to_numpy()*r.scale.to_numpy(); f=p*r.scale.to_numpy()
    return dict(n=len(y),series_dates=int(r[["store_id","product_id","target"]].drop_duplicates().shape[0]),
        wape=float(np.abs(y-f).sum()/y.sum()),bias=float((f-y).sum()/y.sum()),
        mae=float(np.abs(y-f).mean()))

def profile(r,p):
    residual=r.y.to_numpy()-p
    global_=np.quantile(residual,QS,method="higher")
    offsets={}
    for h in sorted(r.horizon.unique()):
        err=residual[r.horizon.to_numpy()==h]
        offsets[int(h)]=(np.quantile(err,QS,method="higher") if len(err)>=100 else global_).tolist()
    return offsets

def qpredict(r,p,offsets):
    return np.maximum(0,p[:,None]+np.array([offsets[int(h)] for h in r.horizon]))

def qmetrics(r,p):
    actual=r.y.to_numpy();err=actual[:,None]-p
    return {str(q):{"coverage":float((err[:,i]<=0).mean()),
        "pinball":float(np.mean(np.maximum(q*err[:,i],(q-1)*err[:,i])*r.scale.to_numpy()))}
        for i,q in enumerate(QS)}

def window(d,lo,hi):return d[d.target.between(lo,hi)]

def run(source,repo,out):
    sys.path.insert(0,str(repo/"research"))
    from ml import freshretail_benchmark as fr
    import sklearn, pyarrow
    for part,expected in SOURCE_HASH.items():
        if sha(source/f"{part}.parquet")!=expected:raise ValueError(f"{part} source hash differs")
    # Keep scale strictly outside all validation windows (old build CUT was later).
    fr.CUT=pd.Timestamp("2024-12-31")
    raw,sample=fr.load(source/"train.parquet",source/"eval.parquet",mod=40,remainder=2)
    d,feats,scale=fr.build(raw)
    del raw
    print("sample",sample,len(scale),len(d),flush=True)
    records={n:[] for n in NAMES}
    for cutoff,lo,hi in FOLDS:
        tr=d[d.target<=cutoff]; va=window(d,lo,hi); va=va[va.target_known]
        assert tr.target.max()<va.origin.min() and len(va)>100
        for n in NAMES:
            m=fit(n,tr,feats)
            result=point_metrics(va,predict(n,m,va,feats))
            records[n].append(result)
            print("fold",lo,n,result["wape"],flush=True)
    ranking={n:float(np.mean([v["wape"] for v in m])) for n,m in records.items()}
    chosen=min(ranking,key=ranking.get)
    print("LOCKED_SELECTION",chosen,ranking,flush=True)
    tr=d[d.target<=FINAL_CUT];cal=window(d,*CAL);cal=cal[cal.target_known]
    assert tr.target.max()<cal.origin.min()
    models={n:fit(n,tr,feats) for n in NAMES}
    offsets={n:profile(cal,predict(n,m,cal,feats)) for n,m in models.items()}
    # Official test is scored only after candidate and quantile profile are fixed.
    t=window(d[d.official_eval],*TEST)
    assert cal.target.max()<t.origin.min()
    known=t[t.target_known];censored=t[~t.target_known];assert len(known)>100
    scores={};curves={}
    for n,m in models.items():
        p=predict(n,m,known,feats);pq=qpredict(known,p,offsets[n])
        scores[n]={"point":point_metrics(known,p),"quantiles":qmetrics(known,pq),
                   "censored_below_observed_lower_bound_fraction":float((predict(n,m,censored,feats)<censored.y.to_numpy()).mean())}
        curves[n]={str(int(h)):{"point":point_metrics(known[known.horizon==h],p[known.horizon.to_numpy()==h]),
                "quantiles":qmetrics(known[known.horizon==h],pq[known.horizon.to_numpy()==h])} for h in sorted(known.horizon.unique())}
        print("TEST",n,scores[n],flush=True)
    out.mkdir(parents=True,exist_ok=False)
    art=out/"model.joblib"
    joblib.dump({"model":models[chosen],"selected":chosen,"features":feats,"series_scale":scale,
                 "offsets_by_horizon":offsets[chosen],"research_only":True,
                 "training_target":"estimated censored labels only if selected corrected; true latent demand unobservable",
                 "sample_hash_modulus":40,"sample_hash_remainder":2},art,compress=3)
    restored=joblib.load(art)
    diff=float(np.max(np.abs(predict(chosen,restored["model"],known,feats)-predict(chosen,models[chosen],known,feats))))
    report={"source":"Dingdong-Inc/FreshRetailNet-LT; CC BY 4.0; normalized real sales quantities, not stems",
            "source_sha256":SOURCE_HASH,"code_sha256":sha(__file__),
            "sample":{**sample,"used_series":len(scale),"forecast_rows":len(d),"hash_modulus":40,"hash_remainder":2,
                      "disjoint_prior_mod10_residues":[0,1],"scale_cutoff":"2024-12-31"},
            "protocol":{"rolling_folds":FOLDS,"final_train_cutoff":FINAL_CUT,"calibration":CAL,"official_eval":TEST,
                        "selection":"minimum unweighted mean of fold WAPE, before test scoring; same hyperparameters for HGB versions; scale weighting",
                        "weak_label":"on censored training rows max(observed sales, as-of seasonal uncensored estimate), 0.25 weight; not true demand",
                        "n_train":len(tr),"n_calibration_uncensored":len(cal),"n_test_all":len(t),"n_test_uncensored":len(known),"n_test_censored":len(censored)},
            "selected":chosen,"validation":records,"validation_mean_wape":ranking,"official_eval":scores,"by_horizon":curves,
            "artifact":{"file":art.name,"sha256":sha(art),"roundtrip_max_abs_difference":diff,"production_eligible":False},
            "environment":{"python":platform.python_version(),"numpy":np.__version__,"pandas":pd.__version__,
                           "sklearn":sklearn.__version__,"pyarrow":pyarrow.__version__,"joblib":joblib.__version__},
            "limitations":["Disjoint product/store series from earlier modulo cohorts, same public source and official dates, not a new domain or time window.",
                           "Stockout target demand unobserved, censored targets never scored as precise demand.",
                           "No flower SKU identity, stem units, costs, lot expiry or actual saved flowers; not production eligible.",
                           "Overlapping horizons, no independence assumptions; quantile residuals empirical, no guarantee."]}
    (out/"metrics.json").write_text(json.dumps(report,indent=2,ensure_ascii=False,allow_nan=False)+"\n")
    print("DONE",chosen,sha(art),flush=True)

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--source",type=Path,required=True);p.add_argument("--repo",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True);a=p.parse_args()
    with threadpool_limits(limits=2):
        run(a.source,a.repo,a.output)
