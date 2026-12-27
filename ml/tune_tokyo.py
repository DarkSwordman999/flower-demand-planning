"""Rolling-origin hyperparameter search, fresh fiscal 2026 holdout and cost proxy."""
import argparse,subprocess
from pathlib import Path
import joblib
import numpy as np
import pandas as pd
from catboost import CatBoostRegressor
from lightgbm import LGBMRegressor
from sklearn.ensemble import HistGradientBoostingRegressor
from .tokyo_benchmark import load,build,metrics,SEED
from .predict_tokyo import read_history
from .lifecycle import reference,drift,atomic_json,sha256,register

def factories():
    f={}
    for depth in (5,7,9):
        f[f"cat_d{depth}"]=lambda depth=depth:CatBoostRegressor(iterations=350,depth=depth,learning_rate=.06,thread_count=4,verbose=False,random_seed=SEED,allow_writing_files=False)
    for leaves in (15,31,63):
        f[f"lgb_leaves{leaves}"]=lambda leaves=leaves:LGBMRegressor(n_estimators=350,learning_rate=.045,num_leaves=leaves,min_child_samples=80,reg_lambda=2,n_jobs=4,verbosity=-1,random_state=SEED)
    for leaves in (15,31):
        f[f"hist_leaves{leaves}"]=lambda leaves=leaves:HistGradientBoostingRegressor(max_iter=220,max_leaf_nodes=leaves,learning_rate=.05,l2_regularization=.5,random_state=SEED)
    return f
def interval(rows,lo,hi):return rows[(rows.origin>=pd.Timestamp(lo)-pd.Timedelta(days=1))&(rows.target<pd.Timestamp(hi))]
def parts(rows):
    folds=[]
    for lo,hi in [("2024-04-01","2024-10-01"),("2024-10-01","2025-04-01"),("2025-04-01","2025-10-01")]:
        folds.append((rows[rows.target<pd.Timestamp(lo)],interval(rows,lo,hi)))
    return folds,rows[rows.target<pd.Timestamp("2025-10-01")],interval(rows,"2025-10-01","2026-04-01"),interval(rows,"2026-04-01","2026-12-01")
def snap(q):
    return {"n_forecasts":len(q),"n_series_dates":q[["series_id","target"]].drop_duplicates().shape[0],"target_min":str(q.target.min().date()),"target_max":str(q.target.max().date())}
def prediction(artifact,x):
    preds={}
    for name in artifact["ensemble_weights"]:
        preds[name]=x[name].fillna(x.seasonal).to_numpy() if name in ("seasonal","mean28") else np.maximum(0,artifact["models"][name].predict(x[artifact["features"]]))
    return sum(artifact["ensemble_weights"][name]*p for name,p in preds.items())
def cost_proxy(y,p,c_short=4.,c_over=1.):
    """Illustrative one-day normalized imbalance penalty; no inventory or realized savings."""
    y=np.asarray(y,float);p=np.asarray(p,float)
    return {"under_stems":float(np.maximum(y-p,0).sum()),"over_stems":float(np.maximum(p-y,0).sum()),
            "cost_units":float((c_short*np.maximum(y-p,0)+c_over*np.maximum(p-y,0)).sum()),
            "assumed_shortage_unit_penalty":c_short,"assumed_overage_unit_penalty":c_over}
def run(data,out,previous=None,registry=None,version=None):
    old,selected,meta=load(data)
    fresh=read_history([data/"2026.csv"])
    if fresh.date.min()<pd.Timestamp("2026-04-01") or fresh.date.max()>=pd.Timestamp("2026-12-01"):raise ValueError("Expected fixed April-Nov 2026 source")
    d=pd.concat([old,fresh],ignore_index=True)
    if d.duplicated(["date","market","product"]).any():raise ValueError("Duplicate observation")
    rows,features=build(d,selected);folds,tr,cal,test=parts(rows)
    print("sample",len(d),len(fresh),snap(test),flush=True)
    grid=factories();record={};oof={}
    for name,make in grid.items():
        outfold=[];preds=[]
        for a,v in folds:
            m=make();m.fit(a[features],a.y);q=np.maximum(0,m.predict(v[features]))
            outfold.append(metrics(v,q));preds.append(q)
        oof[name]=preds
        record[name]={"folds":outfold,"mean_wape":float(np.mean([r["wape"] for r in outfold]))}
        print(name,record[name]["mean_wape"],flush=True)
    # Choose top 3 by mean rolling WAPE; compare predeclared blend across same folds.
    top=sorted(record,key=lambda n:record[n]["mean_wape"])[:3]
    w=np.array([1/record[n]["mean_wape"]**2 for n in top]);w/=w.sum()
    blend=[sum(weight*oof[name][i] for name,weight in zip(top,w)) for i in range(len(folds))]
    blend_metrics=[metrics(v,p) for (_,v),p in zip(folds,blend)]
    record["ensemble"]={"folds":blend_metrics,"mean_wape":float(np.mean([m["wape"] for m in blend_metrics]))}
    winner=min(record,key=lambda k:record[k]["mean_wape"])
    weights=dict(zip(top,w.tolist())) if winner=="ensemble" else {winner:1.}
    models={}
    for n in set(top+[winner]) - {"ensemble"}:
        m=grid[n]();m.fit(tr[features],tr.y);models[n]=m
    # Fit quantile models before opening the fresh 2026 test. Calibration uses disjoint six months.
    qvalues=(.05,.5,.8,.95);qmodels={}
    for q in qvalues:
        m=LGBMRegressor(objective="quantile",alpha=q,n_estimators=350,learning_rate=.045,num_leaves=31,n_jobs=4,verbosity=-1,random_state=SEED)
        m.fit(tr[features],tr.y);qmodels[q]=m
    qc=np.sort(np.maximum(0,np.column_stack([qmodels[q].predict(cal[features]) for q in qvalues])),axis=1)
    offsets=[float(np.quantile(cal.y.to_numpy()-qc[:,i],q,method="higher")) for i,q in enumerate(qvalues)]
    ref=reference(tr[features])
    artifact={"models":models,"quantiles":qmodels,"quantile_offsets":offsets,"selected":selected,"features":features,"ensemble_weights":weights,
              "selected_model":winner,"reference":ref,"point_reference":reference(pd.DataFrame({"normalized_point":prediction({"models":models,"features":features,"ensemble_weights":weights},cal)}))}
    pred=prediction(artifact,test)
    qraw=np.sort(np.maximum(0,np.column_stack([qmodels[q].predict(test[features]) for q in qvalues])),axis=1)
    qcal=np.sort(np.maximum(0,qraw+offsets),axis=1)
    # Old trained model is frozen, not selected on the new holdout.
    old_pred=prediction(joblib.load(previous),test) if previous else None
    h1=test.horizon.to_numpy()==1;y=test.y.to_numpy()*test.scale.to_numpy();scale=test.scale.to_numpy()
    rep={"metadata":meta,"fresh_2026":{"url":"https://www.opendata.metro.tokyo.lg.jp/shijyou/2026/result_quantity_flower.csv","sha256":sha256(data/"2026.csv"),"observations":len(fresh),"date_min":str(fresh.date.min().date()),"date_max":str(fresh.date.max().date())},
       "selected":winner,"weights":weights,"folds":[{"train":snap(a),"validation":snap(v)} for a,v in folds],"final_train":snap(tr),"calibration":snap(cal),"fresh_test":snap(test),"candidate_results":record,
       "test":{winner:metrics(test,pred),"seasonal":metrics(test,test.seasonal.to_numpy()),**{n:metrics(test,m.predict(test[features])) for n,m in models.items()}},"quantiles":{"coverage":{str(q):float(np.mean(test.y.to_numpy()<=qcal[:,i])) for i,q in enumerate(qvalues)},"offsets":offsets},
       "drift":drift(test[features],ref),"prediction_drift":drift(pd.DataFrame({"normalized_point":pred}),artifact["point_reference"]),
       "observed_volume_cost_proxy_h1":{"point":cost_proxy(y[h1],pred[h1]*scale[h1]),"seasonal":cost_proxy(y[h1],test.seasonal.to_numpy()[h1]*scale[h1]),"p80":cost_proxy(y[h1],qcal[h1,2]*scale[h1]),"note":"Real observed wholesale quantities, hypothetical cost ratio 4:1; no actual stock, shortage, spoilage, prices or procurement saving."}}
    if old_pred is not None:rep["test"]["frozen_previous_ensemble"]=metrics(test,old_pred)
    out.mkdir(parents=True,exist_ok=True);joblib.dump(artifact,out/"model.joblib",compress=3);atomic_json(out/"metrics.json",rep)
    manifest={"schema":features,"domain":"flower-tokyo","source":"Tokyo wholesale market negotiated cut-flower stems","data_sha256":{str(y):sha256(data/f"{y}.csv") for y in (2023,2024,2025,2026)},"git_sha":subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),
      "metrics":rep["test"][winner],"production_eligible":False,"limitations":["conditional on reported wholesale sales, not florist retail demand","no inventory or realized business savings","only trained series"],"selection":winner}
    atomic_json(out/"metadata.json",manifest)
    if registry:register(registry,version,out/"model.joblib",manifest)
    print("Selected",winner,rep["test"],flush=True)
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--data",type=Path,required=True);p.add_argument("--output",type=Path,required=True);p.add_argument("--previous",type=Path);p.add_argument("--registry",type=Path);p.add_argument("--version")
    a=p.parse_args()
    if bool(a.registry)!=bool(a.version):p.error("--registry and --version required together")
    run(a.data,a.output,a.previous,a.registry,a.version)
if __name__=="__main__":main()
