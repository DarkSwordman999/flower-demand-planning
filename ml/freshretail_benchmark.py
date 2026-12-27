"""FreshRetailNet-LT independent retail experiment; censored sales are never true demand labels."""
import argparse
from pathlib import Path
import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from .lifecycle import atomic_json,sha256

KEYS=["store_id","product_id"]
COLS=["city_id",*KEYS,"dt","sale_amount","stock_hour6_22_cnt","discount"]
HORIZONS=(1,7,14)
CUT=pd.Timestamp("2025-05-15")
def load(train,eval_,mod=10,remainder=0):
    if mod<1 or not 0<=remainder<mod:raise ValueError("Invalid hash selection")
    t=pd.read_parquet(train,columns=COLS);e=pd.read_parquet(eval_,columns=COLS)
    if len(t)!=7869549 or len(e)!=70000:raise ValueError("Unexpected source snapshot")
    # Select official eval series by key only, never by target/stockout or post-test quality.
    choices=e[KEYS].drop_duplicates()
    chosen=choices[pd.util.hash_pandas_object(choices,index=False)%mod==remainder]
    a=t.merge(chosen,on=KEYS,validate="many_to_one");b=e.merge(chosen,on=KEYS,validate="many_to_one")
    a["official_eval"]=False;b["official_eval"]=True
    d=pd.concat([a,b],ignore_index=True);d.dt=pd.to_datetime(d.dt,errors="raise")
    if d.duplicated([*KEYS,"dt"]).any() or d[COLS].isna().any().any() or (d.sale_amount<0).any() or not d.stock_hour6_22_cnt.between(0,16).all():raise ValueError("Invalid source rows")
    if a.empty or b.empty or pd.to_datetime(a.dt).max()>=pd.to_datetime(b.dt).min():raise ValueError("Wrong official split")
    return d,{"sampled_series_before_history_filter":len(chosen),"sampled_train_rows":len(a),"sampled_eval_rows":len(b)}
def build(d):
    blocks=[];scale_map={}
    for key,g in d.groupby(KEYS,sort=True):
        g=g.sort_values("dt").set_index("dt")
        dates=pd.date_range(g.index.min(),g.index.max());g=g.reindex(dates)
        known=g.sale_amount.where(g.stock_hour6_22_cnt.eq(0))
        past=known.loc[known.index<=CUT]
        if past.count()<40 or past.mean()<=0:continue
        scale=float(past.mean());scale_map[key]=scale
        all_sales=g.sale_amount/scale;uncensored=known/scale
        f=pd.DataFrame(index=dates)
        for k in (0,1,2,7,14,28):
            f[f"sales_lag{k}"]=all_sales.shift(k)
            f[f"known_lag{k}"]=uncensored.shift(k)
        for n in (7,14,28,56):
            f[f"sales_mean{n}"]=all_sales.rolling(n,min_periods=1).mean()
            f[f"known_mean{n}"]=uncensored.rolling(n,min_periods=1).mean()
            f[f"known_count{n}"]=uncensored.rolling(n,min_periods=1).count()
            f[f"stockout_mean{n}"]=g.stock_hour6_22_cnt.rolling(n,min_periods=1).mean()
        f["discount_as_of"]=g.discount
        f["log_scale"]=np.log(scale)
        for h in HORIZONS:
            x=f.copy();target=dates+pd.to_timedelta(h,unit="D")
            x["horizon"]=h
            x["target_week_sin"]=np.sin(2*np.pi*target.dayofweek/7)
            x["target_week_cos"]=np.cos(2*np.pi*target.dayofweek/7)
            x["annual_sin"]=np.sin(2*np.pi*target.dayofyear/365.25)
            x["annual_cos"]=np.cos(2*np.pi*target.dayofyear/365.25)
            for name,signal in (("seasonal_sales",all_sales),("seasonal_known",uncensored)):
                base=pd.Series(np.nan,index=dates)
                for k in range(7,43,7):
                    if k>=h:base=base.fillna(signal.shift(k-h))
                fallback=signal.rolling(28,min_periods=1).mean().fillna(signal.ffill())
                x[name]=base.fillna(fallback)
            x["origin"]=dates;x["target"]=target;x["y"]=all_sales.shift(-h).values
            x["target_known"]=g.stock_hour6_22_cnt.shift(-h).eq(0).to_numpy()
            x["official_eval"]=g.official_eval.shift(-h).eq(True).to_numpy()
            x["scale"]=scale;x["store_id"]=key[0];x["product_id"]=key[1]
            x=x[(x.origin>=dates.min()+pd.Timedelta(days=56))&x.y.notna()&x.seasonal_sales.notna()&x.seasonal_known.notna()]
            blocks.append(x)
    out=pd.concat(blocks,ignore_index=True)
    feats=[c for c in out if c not in {"origin","target","y","target_known","official_eval","scale",*KEYS}]
    out[feats]=out[feats].astype(np.float32)
    return out,feats,scale_map
def ratios(rows,p):
    y=rows.y.to_numpy()*rows.scale.to_numpy();p=np.maximum(0,p)*rows.scale.to_numpy()
    den=y.sum()
    if den<=0:raise ValueError("No positive sales denominator")
    return {"n":len(rows),"series_dates":int(rows[[*KEYS,"target"]].drop_duplicates().shape[0]),"wape":float(abs(y-p).sum()/den),"bias":float((p-y).sum()/den),"mae_normalized_units":float(abs(y-p).mean())}
def window(d,lo,hi):return d[(d.target>=pd.Timestamp(lo))&(d.target<=pd.Timestamp(hi))]
def fit_model(rows,feats,loss="absolute_error",quantile=None):
    k={"loss":loss}
    if quantile is not None:k["quantile"]=quantile
    return HistGradientBoostingRegressor(max_iter=160,max_leaf_nodes=31,learning_rate=.07,l2_regularization=1,random_state=42,early_stopping=False,**k).fit(rows[feats],rows.y)
def run(train,eval_,output,mod):
    raw,meta=load(train,eval_,mod);d,feats,scale=build(raw)
    tr=d[d.target<=CUT];val=window(d,"2025-06-01","2025-06-21");cal=window(d,"2025-06-22","2025-06-30")
    t=d[d.official_eval&d.target.between("2025-07-14","2025-07-20")]
    assert val.origin.min()>CUT and t.origin.min()>=cal.target.max()
    if tr.empty or val.empty or cal.empty or t.empty:raise ValueError("Empty partition")
    train_known=tr[tr.target_known];v=val[val.target_known];c=cal[cal.target_known];test=t[t.target_known]
    assert len(v)>100 and len(c)>100 and len(test)>100
    scores={};models={}
    for n,r in (("all_sales",tr),("uncensored_only",train_known)):
        m=fit_model(r,feats);models[n]=m
        scores[n]={"validation":ratios(v,m.predict(v[feats]))};print(n,scores[n],flush=True)
    for n in ("seasonal_sales","seasonal_known"):scores[n]={"validation":ratios(v,v[n].to_numpy())}
    chosen=min(scores,key=lambda n:scores[n]["validation"]["wape"])
    print("Selected before official test",chosen,flush=True)
    for n in scores:
        pred=models[n].predict(test[feats]) if n in models else test[n].to_numpy()
        scores[n]["official_test_uncensored"]=ratios(test,pred)
    quantiles={}
    qmodels={}
    for q in (.5,.8,.95):
        m=fit_model(train_known,feats,loss="quantile",quantile=q);qmodels[q]=m
        offset=float(np.quantile(c.y.to_numpy()-m.predict(c[feats]),q,method="higher"))
        quantiles[str(q)]={"offset":offset}
    qs=sorted(qmodels)
    rawq=np.column_stack([qmodels[q].predict(test[feats])+quantiles[str(q)]["offset"] for q in qs])
    predq=np.sort(np.maximum(0,rawq),axis=1)
    for i,q in enumerate(qs):
        actual=test.y.to_numpy();error=actual-predq[:,i]
        quantiles[str(q)].update(coverage=float((actual<=predq[:,i]).mean()),pinball=float((np.maximum(q*error,(q-1)*error)*test.scale.to_numpy()).mean()))
    censored=t[~t.target_known];lower={}
    for n in scores:
        p=models[n].predict(censored[feats]) if n in models else censored[n].to_numpy()
        lower[n]={"n":len(censored),"prediction_below_observed_sales_fraction":float((np.maximum(p,0)<censored.y.to_numpy()).mean())}
    report={"source":"Dingdong-Inc/FreshRetailNet-LT; CC BY 4.0; normalized sales quantities, not stems",
            "source_sha256":{"train":sha256(train),"eval":sha256(eval_)},"sample":{**meta,"used_series":len(scale),"rows":len(raw),"key_hash_modulus":mod},
            "train":{"all":len(tr),"uncensored":len(train_known)},"validation":{"all":len(val),"uncensored":len(v)},"calibration":{"all":len(cal),"uncensored":len(c)},
            "official_test":{"all":len(t),"uncensored":len(test),"censored":len(censored),"horizons":list(HORIZONS)},"selected":chosen,"models":scores,"quantile":quantiles,
            "censored_lower_bound_only":lower,"limitations":["normalized units; no flower product identity or actual lot costs","censored demand unobservable; lower-bound diagnostic only","research only"],"feature_count":len(feats)}
    output.mkdir(parents=True,exist_ok=False)
    atomic_json(output/"metrics.json",report)
    joblib.dump({"model":models.get(chosen),"models":models,"quantile_models":qmodels,"quantile_offsets":quantiles,"features":feats,"series_scale":scale,"selected":chosen,"research_only":True},output/"model.joblib",compress=3)
    print("FINAL",report["official_test"],scores,quantiles,flush=True)
def main():
    p=argparse.ArgumentParser(description=__doc__)
    for n in ("train","eval","output"):p.add_argument("--"+n,type=Path,required=True)
    p.add_argument("--mod",type=int,default=10)
    a=p.parse_args();run(a.train,a.eval,a.output,a.mod)
if __name__=="__main__":main()
