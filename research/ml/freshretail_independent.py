"""Fresh retail validation on a disjoint series hash sample, with conditional uncertainty."""
import argparse
from pathlib import Path
import joblib
import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor
from xgboost import XGBRegressor
from .freshretail_benchmark import load,build,window,ratios,CUT,fit_model,HORIZONS
from .lifecycle import atomic_json,sha256

LEVELS=(.5,.8,.95)

def group_keys(rows,mode):
    h=rows.horizon.to_numpy().astype(int)
    if mode=="global":return np.full(len(rows),"all")
    if mode=="horizon":return h.astype(str)
    if mode=="horizon_stockout":
        return np.char.add(np.char.add(h.astype(str),":"),np.where(rows.stockout_mean28.to_numpy()>=2,"high","low"))
    raise ValueError("Unknown offset mode")

def offsets(rows,raw,mode,minimum=150):
    """Residual quantile fitted only on already observed outcomes."""
    y=rows.y.to_numpy();keys=group_keys(rows,mode);profiles={}
    for i,q in enumerate(LEVELS):
        err=y-raw[:,i];base=float(np.quantile(err,q,method="higher"))
        profiles[str(q)]={"global":base,"groups":{str(k):float(np.quantile(err[keys==k],q,method="higher"))
            for k in np.unique(keys) if (keys==k).sum()>=minimum}}
    return profiles

def apply_offsets(rows,raw,mode,profiles):
    keys=group_keys(rows,mode)
    adj=np.column_stack([raw[:,i]+np.array([profiles[str(q)]["groups"].get(str(k),profiles[str(q)]["global"]) for k in keys])
                         for i,q in enumerate(LEVELS)])
    return np.sort(np.maximum(adj,0),axis=1)

def quantile_metrics(rows,pred):
    y=rows.y.to_numpy();scale=rows.scale.to_numpy()
    result={}
    for i,q in enumerate(LEVELS):
        err=y-pred[:,i]
        result[str(q)]={"coverage":float((err<=0).mean()),"pinball":float(np.mean(np.maximum(q*err,(q-1)*err)*scale))}
    return result

def predict_research(artifact,features):
    """Prepared origin-only numeric features, normalized units; no purchase execution."""
    if artifact.get("research_only") is not True or set(features)!=set(artifact["features"]):
        raise ValueError("Exact research feature schema required")
    x=features[artifact["features"]]
    if np.isinf(x.to_numpy()).any():raise ValueError("Infinite features")
    name=artifact["selected_point"]
    point=x["seasonal_known"].to_numpy() if name=="seasonal_known" else artifact["point_models"][name].predict(x)
    raw=np.column_stack([artifact["quantile_models"][q].predict(x) for q in LEVELS])
    q=apply_offsets(x,raw,artifact["mode"],artifact["offsets"])
    if not np.isfinite(point).all() or not np.isfinite(q).all():raise ValueError("Invalid forecast")
    return np.column_stack([np.maximum(point,0),q])


def run(train,eval_,prior,output):
    raw,meta=load(train,eval_,10,1);d,feats,scale=build(raw)
    tr=d[d.target<=CUT];val=window(d,"2025-06-01","2025-06-10")
    fitcal=window(d,"2025-06-01","2025-06-10");selectcal=window(d,"2025-06-25","2025-06-30")
    t=d[d.official_eval&d.target.between("2025-07-14","2025-07-20")]
    assert val.origin.min()>CUT and selectcal.origin.min()>fitcal.target.max() and t.origin.min()>=selectcal.target.max()
    tr=tr[tr.target_known];v=val[val.target_known];c1=fitcal[fitcal.target_known];c2=selectcal[selectcal.target_known];test=t[t.target_known]
    assert min(map(len,(tr,v,c1,c2,test)))>100
    frozen=joblib.load(prior);assert frozen["research_only"] and frozen["features"]==feats and not set(frozen["series_scale"])&set(scale)
    point={"hgb":fit_model(tr,feats),"xgb":XGBRegressor(objective="reg:absoluteerror",n_estimators=220,max_depth=6,learning_rate=.07,subsample=.9,colsample_bytree=.9,n_jobs=2,tree_method="hist",max_bin=63,random_state=42).fit(tr[feats],tr.y)}
    baseline={"seasonal_known":v.seasonal_known.to_numpy(),"frozen_stage8":frozen["model"].predict(v[feats])}
    validation={k:ratios(v,m.predict(v[feats])) for k,m in point.items()}
    validation.update({k:ratios(v,p) for k,p in baseline.items()})
    selected=min(validation,key=lambda k:validation[k]["wape"])
    print("point selection",selected,validation,flush=True)
    qmodels={q:fit_model(tr,feats,loss="quantile",quantile=q) for q in LEVELS}
    qraw=lambda r:np.column_stack([qmodels[q].predict(r[feats]) for q in LEVELS])
    r1,r2=qraw(c1),qraw(c2);profiles={};selection={}
    for mode in ("global","horizon","horizon_stockout"):
        profile=offsets(c1,r1,mode);profiles[mode]=profile
        selection[mode]=quantile_metrics(c2,apply_offsets(c2,r2,mode,profile))
    # Prefer lowest P95 pinball among configurations with coverage at least 92%; if none, prioritize coverage.
    admissible=[k for k,m in selection.items() if m["0.95"]["coverage"]>=.92]
    chosen=min(admissible,key=lambda k:selection[k]["0.95"]["pinball"]) if admissible else max(selection,key=lambda k:selection[k]["0.95"]["coverage"])
    import pandas as pd
    merged=pd.concat([c1,c2],ignore_index=True);profiles={mode:offsets(merged,np.concatenate([r1,r2]),mode) for mode in profiles}
    rawtest=qraw(test)
    results={k:ratios(test,m.predict(test[feats])) for k,m in point.items()};results.update(seasonal_known=ratios(test,test.seasonal_known.to_numpy()),frozen_stage8=ratios(test,frozen["model"].predict(test[feats])))
    qtest={k:quantile_metrics(test,apply_offsets(test,rawtest,k,p)) for k,p in profiles.items()}
    old=np.column_stack([frozen["quantile_models"][q].predict(test[feats])+frozen["quantile_offsets"][str(q)]["offset"] for q in LEVELS])
    qtest["frozen_stage8"]=quantile_metrics(test,np.sort(np.maximum(0,old),axis=1))
    byh={str(h):quantile_metrics(test[test.horizon==h],apply_offsets(test,rawtest,chosen,profiles[chosen])[test.horizon.to_numpy()==h]) for h in HORIZONS}
    report={"description":"disjoint hash residue 1; stage8 residue 0; actual observed no-stockout retail targets; selection before official eval",
        "source_sha256":{"train":sha256(train),"eval":sha256(eval_),"frozen_model":sha256(prior)},"sample":{**meta,"series":len(scale),"rows":len(raw)},
        "counts":{"training_uncensored":len(tr),"validation_uncensored":len(v),"calibration_fit_uncensored":len(c1),"calibration_selection_uncensored":len(c2),"official_eval_all":len(t),"official_eval_uncensored":len(test)},
        "point_selection":selected,"point_validation":validation,"point_test":results,"quantile_mode":chosen,"quantile_validation":selection,"quantile_test":qtest,"chosen_by_horizon":byh,
        "limitations":["not flowers; normalized sales units","latent stockout demand unobservable","conditional coverage not guaranteed under drift; no production promotion"]}
    output.mkdir(parents=True,exist_ok=False);atomic_json(output/"metrics.json",report)
    if selected=="frozen_stage8":point[selected]=frozen["model"]
    joblib.dump({"point_models":point,"selected_point":selected,"quantile_models":qmodels,"mode":chosen,"offsets":profiles[chosen],"features":feats,"series_scale":scale,"research_only":True},output/"model.joblib",compress=3)
    print("FINAL",report,flush=True)
def main():
    p=argparse.ArgumentParser(description=__doc__)
    for n in ("train","eval","prior","output"):p.add_argument("--"+n,type=Path,required=True)
    a=p.parse_args();run(a.train,a.eval,a.prior,a.output)
if __name__=="__main__":main()
